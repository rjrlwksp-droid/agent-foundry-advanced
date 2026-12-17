"""Explainable prompt routing. Pure planning; quota never participates."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from .roles import UNBOUND, pair
from .runtime import StopRun

MODES = ("auto", "solo", "parallel", "review", "images")
TAGS = {
    "단독": "solo",
    "병렬": "parallel",
    "외감": "review",
    "교차검토": "review",
    "이미지": "images",
    **{k: k for k in MODES},
}
TAG = re.compile(r"^\s*\[([^\]\n]+)]\s*")
NEGATIVE = re.compile(
    r"(?:codex\s+only|only\s+codex|no (?:external|parallel|delegation|carbon|agy)|"
    r"(?:do not|don['’]t|never|avoid|without)\s+(?:use\s+)?(?:share|send|delegate|parallel|external|agy|carbon|an? external)|"
    r"코덱스\s*(?:만|단독)|codex\s*(?:만|단독)|단독으로|혼자서|"
    r"(?:외부|외감|병렬|위임|다른\s*모델|에이전트|카본|carbon|agy).{0,14}(?:금지|없이|말고|제외|하지\s*마|쓰지\s*마|안\s*돼|금물|필요\s*없))",
    re.IGNORECASE,
)
IMAGE = re.compile(
    r"이미지|아이콘|일러스트|삽화|포스터|그림|썸네일|사진|렌더링|시안|나노\s*바나나|\b(?:images?|icons?|illustrations?|artworks?|posters?|thumbnails?|sprites?|renders?|nano banana)\b",
    re.IGNORECASE,
)
CREATE = re.compile(
    r"생성|제작|그려|만들|뽑아|만드|generate|draw|create|render|produce|make|design", re.IGNORECASE
)
COUNT_KO = re.compile(r"(?<![\d.])(\d{1,5})\s*(?:장의?|컷|종|개|점|매|가지)(?![가-힣]*원)")
COUNT_EN = re.compile(
    r"\b(\d{1,5})\s+(?:[\w-]+\s+){0,3}(?:images?|icons?|illustrations?|posters?|sprites?|thumbnails?|renders?)\b",
    re.IGNORECASE,
)
REVIEW = re.compile(
    r"외감|교차\s*(?:리뷰|검토|감사|검증)|독립\s*(?:리뷰|검토|감사)|(?:carbon|카본).{0,28}(?:검토|리뷰|감사|audit|review)|(?:review|audit).{0,24}\bcarbon\b|\b(?:independent|external|cross[- ]model)\s+(?:review|audit)\b",
    re.IGNORECASE,
)
PARALLEL = re.compile(
    r"(?:병렬로|병렬\s*(?:조사|검토|분석|처리해)|동시에\s*(?:조사|검토|분석)|두\s*(?:모델|관점).{0,10}(?:비교|검토|조사)|"
    r"\bin parallel\b|\bparallel (?:research|analysis|review)|\btwo independent perspectives\b)",
    re.IGNORECASE,
)
DEPENDENT = re.compile(
    r"순서대로|끝나면|이어서|한\s*장씩|같은\s*(?:파일|캐릭터|인물)|일관성|연속\s*(?:장면|컷)|동일\s*인물|"
    r"\b(?:sequential(?:ly)?|same (?:file|subject|character)|consistent (?:identity|character|style)|one at a time|then use)\b",
    re.IGNORECASE,
)
META = re.compile(
    r"(?:방법|어떻게|차이|가능해|할\s*수\s*있|설명해|비용|예시만)|^(?:how|why|what|can you explain|explain|compare costs)\b",
    re.IGNORECASE,
)
OTHER_OUTPUT = re.compile(
    r"(?:도구|기능|스크립트|프롬프트|코드|프로그램|알고리즘|샘플\s*코드|앱|웹사이트|설명서|계획서)|\b(?:tool|script|function|prompt|program|algorithm|code|plan|app|website|instructions?)s?\b",
    re.IGNORECASE,
)
BOTH = re.compile(
    r"(?:gpt\s*image|지피티\s*이미지|codex).{0,65}(?:nano\s*banana|나노\s*바나나|agy)|"
    r"(?:nano\s*banana|나노\s*바나나|agy).{0,65}(?:gpt\s*image|지피티\s*이미지|codex)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Route:
    mode: str
    reason: str
    workers: tuple[str, ...]
    count: int = 1
    forced: bool = False
    image_batch: bool = False

    def public(self):
        return {
            **asdict(self),
            "uses_external_provider": len(self.workers) > 1,
            "primary_configured": self.workers[0] != UNBOUND[0],
            "uses_quota_to_route": False,
            "executed": False,
        }


def decide(
    request: str,
    config: dict,
    *,
    mode: str = "auto",
    count: int | None = None,
    items: list[str] | None = None,
) -> tuple[Route, str]:
    both = pair(config)
    single = both[:1]
    request = request.strip()
    tag = TAG.match(request)
    if tag and tag[1].casefold() in TAGS:
        tagged = TAGS[tag[1].casefold()]
        if mode != "auto" and tagged not in (mode, "auto"):
            raise StopRun("Conflicting mode and prompt tag")
        if mode == "auto":
            mode = tagged
        request = request[tag.end() :].strip()
        extra = TAG.match(request)
        if extra and extra[1].casefold() in TAGS:
            raise StopRun("Choose one prompt tag")
    if mode not in MODES or not request:
        raise StopRun("Give a non-empty request and a supported mode")
    if items is not None:
        if (
            not isinstance(items, list)
            or not items
            or not all(isinstance(v, str) and v.strip() for v in items)
        ):
            raise StopRun("Items must be a non-empty array of prompt strings")
        if count is not None and count != len(items):
            raise StopRun("Image count and item list disagree")
        count = len(items)
    match = COUNT_KO.search(request) or COUNT_EN.search(request)
    image = bool(
        count is not None
        or mode == "images"
        or (
            IMAGE.search(request)
            and CREATE.search(request)
            and not OTHER_OUTPUT.search(request)
            and not META.search(request)
        )
    )
    size = count if count is not None else int(match[1]) if image and match else 1
    if type(size) is not int or size < 1 or size > config["max_images"]:
        raise StopRun(f"Image count must be within 1..{config['max_images']}")
    protected = bool(NEGATIVE.search(request) or (items and any(NEGATIVE.search(x) for x in items)))
    explicit_text = "\n".join([request, *(items or [])])
    for name, alias in (("codex", r"codex|코덱스"), ("agy", r"agy|antigravity|안티그래비티")):
        only = re.search(
            rf"(?:\b(?:{alias})\s*(?:only\b|만|단독)|\bonly\s+(?:{alias})\b)", explicit_text, re.IGNORECASE
        )
        excluded = re.search(
            rf"(?:(?:do not|don['’]t|never|without|no)\s+(?:use\s+)?(?:{alias})\b|(?:{alias}).{{0,8}}(?:쓰지\s*마|사용\s*금지|말고|제외))",
            explicit_text,
            re.IGNORECASE,
        )
        if only or excluded:
            protected = True
            if both != UNBOUND and ((only and name != single[0]) or (excluded and name == single[0])):
                raise StopRun("The named tool restriction conflicts with the configured primary")
    if protected and mode not in ("solo", "auto"):
        raise StopRun("Direct-only language conflicts with another provider")
    if count is not None and mode in ("review", "parallel"):
        raise StopRun("Image lists and counts require images or solo mode")
    if mode == "images" and size < 2:
        raise StopRun("The two-provider image route needs at least two images")
    if (mode == "solo" or protected) and DEPENDENT.search(request) and count is None:
        return Route("solo", "shared_state_or_order", single, forced=True), request
    if mode == "solo" or protected:
        return Route("solo", "explicit_single_provider", single, size, True, image), request
    if mode == "images":
        return Route(mode, "explicit_image_split", both, size, True, True), request
    if mode in ("review", "parallel"):
        return Route(mode, "explicit_" + mode, both, 1, True), request
    if count is None and META.search(request):
        return Route("solo", "question_about_work", single), request
    if REVIEW.search(request) and count is None:
        return Route("review", "independent_review", both), request
    if DEPENDENT.search(request):
        if count is not None and count > 1:
            raise StopRun(
                "Independent image jobs cannot share continuity. Use one solo prompt or explicitly select an image route"
            )
        return Route("solo", "shared_state_or_order", single), request
    if (
        image
        and size > 1
        and (size >= config["image_threshold"] or BOTH.search(request) or PARALLEL.search(request))
    ):
        return Route("images", "independent_images", both, size, image_batch=True), request
    if not image and PARALLEL.search(request):
        return Route("parallel", "independent_readers", both), request
    return Route("solo", "default", single, size, image_batch=image), request


def image_jobs(route: Route, request: str, items: list[str] | None) -> list[dict]:
    return [
        {
            "number": i + 1,
            "provider": route.workers[i % len(route.workers)],
            "file": f"image-{i + 1:04}.png",
            "brief": (request + "\n" + items[i].strip()) if items else request,
        }
        for i in range(route.count)
    ]
