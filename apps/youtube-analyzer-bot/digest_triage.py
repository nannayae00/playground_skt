"""
digest_triage.py  v1.0
작성일: 2026-12-05

[개요]
YouTube 센싱 요약 메시지가 "TMI"라는 피드백 (12/5 실행: 신규 52건 중 볼 만한 건 10건 남짓,
선불폰 판매 쇼츠 ~20건·매장 광고·화장품 오탐 '리브엠 워터핏 크림' 등이 목록을 채움).
키워드 매칭만으로는 광고/홍보 쇼츠를 못 거르므로, 한 번의 실행에서 잡힌 신규+급등 영상
제목을 Gemini(flash) 1회 호출로
  - 같은 주제끼리 묶고 (예: KT 냅냅 관련 5건 → 1개 토픽)
  - 토픽별 tier: 주목(경쟁·정책 신호) / 참고(경쟁사 마케팅·소비자 여론) / 접음(광고·홍보·무관)
  - 주목엔 SKT MVNO 관점 한 줄 이유, 접음엔 사유 분류
를 받아 요약 메시지를 압축한다. 실패하면 None → 호출부에서 조회수 기반 폴백.
"""

import json
import logging

import google.generativeai as genai

logger = logging.getLogger(__name__)

MODEL = "gemini-2.5-flash"
FOLD_REASONS = ("선불폰 판매 쇼츠", "매장·사업자 광고", "오탐·무관", "기타 정보성")

_PROMPT = """당신은 SKT MVNO(알뜰폰) 팀의 시장 센싱 담당자입니다.
아래는 오늘 YouTube에서 새로 잡힌 영상(n*)과 조회수가 급등한 영상(v*) 목록입니다.
팀이 텔레그램에서 30초 안에 훑을 수 있게 정리해야 합니다.

[팀 포지션]
당사: SKT망 알뜰폰. 경쟁: KT계열(엠모바일·스카이라이프), LG계열(유모바일·헬로모바일),
금융권 알뜰폰(KB리브모바일·우리WON·토스), MNO 2nd 브랜드/온라인 요금제(SKT 에어, KT 요고·냅냅, LG U+ 너겟).

[작업]
1. 같은 주제(같은 상품·브랜드·정책·사건)를 다루는 영상끼리 하나의 토픽으로 묶으세요.
2. 토픽마다 tier를 정하세요.
   - "주목": 경쟁사 신상품·브랜드·가격 변화, 정책·규제·제도 변화, 업계 사건, 조회수가 큰 여론 이슈 등
     팀이 오늘 알아야 할 시장 신호. 하루 0~5개가 정상이며 억지로 채우지 마세요.
   - "참고": 경쟁사·사업자 공식 채널 마케팅, 알뜰폰 갈아타기 권유 같은 소비자 정보 콘텐츠,
     당사/경쟁사 이용 후기·불만 등 흐름 파악용.
   - "접음": 판매 유도 홍보 쇼츠(특히 선불폰·선불유심 셀프개통 시리즈), 대리점·매장 광고,
     단순 요금제 추천 광고, 키워드만 겹친 무관 영상(화장품·연애 등).
3. "주목"은 why에 SKT MVNO 관점에서 왜 중요한지 한 문장(40자 내외, 구체적으로).
   "접음"은 fold에 다음 중 하나: {fold_reasons}
4. name은 토픽을 한눈에 알 수 있는 짧은 이름(25자 이내, 예: "KT 냅냅 월5.5만 무제한 출시").
   "참고"는 사업자/주제가 드러나게 짧게(예: "유모바일 공식", "알뜰폰 갈아타기 권유").

[출력] JSON만 (마크다운 금지):
{{"topics": [{{"name": "...", "tier": "주목|참고|접음", "why": "주목일 때만", "fold": "접음일 때만", "items": ["n1", "v2", ...]}}]}}
모든 영상 ID가 정확히 한 토픽에 들어가야 합니다.

[영상 목록]
{items}
"""


def triage_videos(new_videos: list, viral: list) -> dict | None:
    """new_videos: [video dict], viral: [(video, info)].
    반환: {"topics": [{name, tier, why, fold, videos:[video...], viral:[(video, info)...]}], "raw": ...}"""
    ids = {}
    lines = []
    for i, v in enumerate(new_videos, 1):
        ids[f"n{i}"] = ("new", v)
        lines.append(f"n{i}. {v.get('title','')} | 채널: {v.get('channel','')} | 조회 {v.get('view_count',0)} | 발행 {v.get('published_at','')}")
    for i, (v, info) in enumerate(viral, 1):
        ids[f"v{i}"] = ("viral", (v, info))
        lines.append(f"v{i}. {v.get('title','')} | 채널: {v.get('channel','')} | 조회 {info.get('prev_count')}→{info.get('new_count')} (+{info.get('increase_pct')}%)")
    if not lines:
        return {"topics": []}

    prompt = _PROMPT.format(fold_reasons=" / ".join(FOLD_REASONS), items="\n".join(lines))
    try:
        resp = genai.GenerativeModel(MODEL).generate_content(prompt)
        raw = resp.text.strip().replace("```json", "").replace("```", "").strip()
        parsed = json.loads(raw)
    except Exception as e:
        logger.warning(f"센싱 요약 트리아지 실패: {e}")
        return None

    topics, used = [], set()
    for t in parsed.get("topics", []):
        tier = t.get("tier")
        if tier not in ("주목", "참고", "접음"):
            tier = "참고"
        topic = {"name": (t.get("name") or "").strip()[:40], "tier": tier,
                 "why": (t.get("why") or "").strip(), "fold": t.get("fold") or "기타 정보성",
                 "videos": [], "viral": []}
        for iid in t.get("items", []):
            if iid in used or iid not in ids:
                continue
            used.add(iid)
            kind, obj = ids[iid]
            (topic["videos"] if kind == "new" else topic["viral"]).append(obj)
        if topic["videos"] or topic["viral"]:
            topics.append(topic)
    # 모델이 빠뜨린 영상은 "참고-기타"로 (조용히 사라지지 않게)
    missing = [iid for iid in ids if iid not in used]
    if missing:
        leftover = {"name": "기타", "tier": "참고", "why": "", "fold": "", "videos": [], "viral": []}
        for iid in missing:
            kind, obj = ids[iid]
            (leftover["videos"] if kind == "new" else leftover["viral"]).append(obj)
        topics.append(leftover)
    return {"topics": topics}
