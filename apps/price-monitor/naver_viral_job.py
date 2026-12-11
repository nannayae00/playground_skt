"""
naver_viral_job.py  v2.0  (2026-12-07)

네이버 블로그·카페 알뜰폰 바이럴 감지.
뽐뿌·디씨·유튜브·뉴스 수집기가 네이버 블로그·카페를 보지 않아, 냅냅 출시(12/1) 때 바이럴의 절반 이상이
빠졌던 것을 메움 (12/1~2 실측: 블로그 29·카페 26건 vs 디씨 7·뽐뿌 1건).

[수정 이력]
v1.1 (2026-12-02): MNO 2nd 브랜드(냅냅·요고·너겟·SKT에어·넘넘) 수집 + 09:20 브랜드별 요약
v2.0 (2026-12-07): 알뜰폰 전체로 확대, 텔레그램은 '바이럴'만
  - 사업자 목록을 따로 만들지 않고 기존 데이터에서 매 실행마다 만든다
      · 대상: KTOA 사업자별 유입(ktoa_mvno_brand_in) 최근 30일에 실적이 있는 사업자
        (망 접미사 제거 후 회사 단위로 묶음, 프리티LG·프리텔레콤SKT → 프리텔레콤)
      · 30일 유입 100건 이상만 따로 검색, 나머지는 다른 검색 결과에서 이름만 대조
      · 검색어: 브랜드 프로필(brand-report/brand_profiles_merged.json)의 match_keywords 중
        소비자가 쓰는 이름(provider_map 에 있거나 '~모바일')으로. 프로필이 없으면 회사명
  - 일반 검색어(알뜰폰 / 알뜰폰 요금제 / 알뜰폰 번호이동)도 조회해서, 검색어와 상관없이
    결과 글마다 모든 사업자·브랜드 이름을 대조해 태그 (알뜰폰 글에 언급된 토스모바일도 잡힘)
  - 요청 수 관리: 사업자 검색은 최신순만, 하루 30건(상한)을 채운 경우에만 정확도순 추가.
    403/429 가 연속 3번이면 남은 검색을 멈춘다 (네이버 차단 방지)
  - --summary(09:20 회차): 전날 바이럴 브랜드만 보낸다. 바이럴 기준(자발 글 = 퀴즈·앱테크·판매·추천인·기사 공유 제외)
      · 자발 글 5건 이상 + 서로 다른 작성자(블로그/카페) 4곳 이상
      · 직전 7일 평균의 2배 이상 (그 브랜드를 수집한 날이 3일 미만이면 이 조건은 생략)
    해당 없으면 아무것도 보내지 않는다. 하루 집계는 naver_viral_daily/{날짜} 에 남김 (기준선 계산용)
  - 기존 브랜드별 요약은 --summary-mode brands 로 계속 쓸 수 있음

[동작]
- 검색어별로 네이버 통합검색 블로그·카페 탭을 하루씩 조회 (기본 최근 2일, MNO 2nd·일반 검색어는 3일).
  네이버 새 검색 화면은 start(페이지) 값을 무시하고 30건만 주므로 날짜를 하루 단위로 쪼갠다.
  하루 조회라 작성일은 그 날짜로 둔다
- 제목+요약(카페는 댓글 미리보기 포함)에 브랜드명이 있어야 태그. 일상어와 겹치는 이름은 통신 단어 동반 필수
- 글 성격: 퀴즈·앱테크 / 판매·추천인(선불폰 개통 영업·추천인 코드) / 기사 공유 / 일반(후기·정리·질문)
- Firestore mvno-data `naver_viral_posts/{url 해시}` 에 저장 (태그된 글만. 처음 본 시각 유지)

[실행]
  python3 naver_viral_job.py                       # 수집
  python3 naver_viral_job.py --dry-run             # 저장 없이 출력만
  python3 naver_viral_job.py --operators-only      # 사업자 목록/검색어만 출력
  python3 naver_viral_job.py --summary-preview 2026-12-06   # 수집 없이 그날 바이럴 리포트 출력
  # 첫 배포: 8일치 수집 → 기준선 생성
  python3 naver_viral_job.py --days 8 --op-days 8 && python3 naver_viral_job.py --rebuild-daily 2026-11-30 2026-12-06
"""
import argparse
import hashlib
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

KST = timezone(timedelta(hours=9))
PROJECT_ID = "mvno-484509"
DATABASE = "mvno-data"
COLLECTION = "naver_viral_posts"
DAILY_COLLECTION = "naver_viral_daily"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
HERE = os.path.dirname(os.path.abspath(__file__))

TELECOM_KW = re.compile(r"요금제|통신|유심|이심|esim|5g|lte|무제한|데이터|번호이동|번이|개통|알뜰|약정|"
                        r"\bkt\b|skt|sk텔레콤|lg\s?u\+|유플|u\+|다이렉트|페이백|포인트", re.I)

# 사업자 이름(단독 인정 안 되는 것) 동반 조건: 알뜰폰 가입 맥락 단어만 (포인트·데이터·인터넷은 TV·은행·여행 글에도 나옴)
MVNO_CTX = re.compile(r"알뜰|유심|이심|esim|요금제|번호이동|번이|셀프\s?개통|개통|선불폰|후불", re.I)
# 동반 이름에서 뺄 것: 은행·그룹 이름은 금융·기업 글에 압도적으로 많이 나옴
WEAK_EXCLUDE_RE = re.compile(r"은행|그룹|플랫폼|인터내셔널|코리아$")
# 판매·추천인 홍보 글 (자발 글에서 제외)
PROMO_RE = re.compile(r"선불폰|선불\s?유심|선불\s?이심|회원번호|추천인|친구\s?초대|초대\s?코드|이벤트\s?코드|친구\s?추천|추천\s?코드")

# 바이럴 기준
VIRAL_MIN_POSTS = 5
VIRAL_MIN_AUTHORS = 4
VIRAL_RATIO = 2.0
BASELINE_DAYS = 7
BASELINE_MIN_DAYS = 3

GENERIC_QUERIES = ["알뜰폰", "알뜰폰 요금제", "알뜰폰 번호이동"]
OPERATOR_ACTIVE_DAYS = 30
OPERATOR_SEARCH_MIN_INFLOW = 100   # 30일 유입이 이보다 적은 사업자는 따로 검색하지 않고 다른 검색 결과에서 이름만 대조
LEGAL_RE = re.compile(r"텔레콤|커뮤니케이션|컴즈|팩토리|은행|그룹|플랫폼|인터내셔널|코리아$|\(주\)")
MNO_BRAND_CODES = {"SKT", "KT", "LGU+", "LGT"}

# MNO 2nd 브랜드 (v1.1 그대로). brand: queries, must(브랜드명 정규식), need_kw, exclude
BRANDS = {
    "냅냅": dict(queries=["냅냅"], must=r"냅냅|napnap|nap\s?nap", need_kw=False,
                exclude=r"스냅냅|마블\s?스냅"),
    "요고": dict(queries=["KT 요고 요금제"], need_kw=False, exclude=r"필요고",
                must=r"kt\s?요고|요고\s?(요금제|다이렉트|모바일|폰|\d{2})|요고\s?[a-z]?\d{2}"),
    "너겟": dict(queries=["너겟 요금제"], need_kw=False, exclude=r"치킨|맥너겟|너겟\s?소스",
                must=r"(lg|u\+|유플러스|유플)\s?너겟|너겟\s?(요금제|폰|5g|\d{2}|유심|가입)|nugget"),
    "SKT에어": dict(queries=["SKT 에어 요금제"], need_kw=False,
                   exclude=r"아이폰\s?\d*\s?에어|iphone\s?\d*\s?air|갤럭시\s?\S*\s?에어|맥북\s?에어|아이패드\s?에어|"
                           r"에어컨|에어팟|에어프라이어|에어부산|에어서울|에어백|에어조던|에어맥스",
                   must=r"skt\s?에어|sk\s?텔레콤\s?에어|에어\s?(요금제|유심|가입|앱|포인트|\d{1,3}\s?gb)|air\s?by\s?sk|에어바이\s?sk|sk\s?air"),
    "넘넘": dict(queries=["넘넘 요금제"], need_kw=False, exclude="",
                must=r"(lg|u\+|유플러스|유플)\s?넘넘|넘넘\s?(요금제|플랜|모바일|유심|5g)"),
}
for _cfg in BRANDS.values():
    _cfg.update(group="MNO 2nd", strong=None, weak=None)

TABS = {"blog": r"blog\.naver\.com/[^/?#]+/\d+", "cafe": r"cafe\.naver\.com/[^/?#]+/\d+"}
DATE_RE = re.compile(r"(20\d\d)\.\s?(\d{1,2})\.\s?(\d{1,2})\.|(\d+)\s?(분|시간|일|주) 전|어제")
QUIZ_RE = re.compile(r"퀴즈|정답|앱테크|행퀴|초성|캐시워크|모니모|타임스프레드|출석체크")
NEWS_RE = re.compile(r"\(종합\)|\[포토\]|기자\b|뉴스\]|\bhttps?://(?!(blog|cafe|m\.blog|m\.cafe)\.naver)")


class Blocked(Exception):
    pass


# ══════════════════════════════════════════════════════════════════════════════
# 사업자 목록 (기존 데이터에서 생성)
# ══════════════════════════════════════════════════════════════════════════════

_SUFFIX_RE = re.compile(r"(\(재판매\)|\(미사용\)|\((LG|KT|SKT)\)|SKT|KT|LGU|LG)$")


def _company(brand_code_name):
    """KTOA 사업자 이름에서 망 접미사 제거: 프리티LG → 프리티, KCT(재판매) → KCT"""
    n = brand_code_name.strip()
    prev = None
    while prev != n:
        prev, n = n, _SUFFIX_RE.sub("", n).strip()
    return n or brand_code_name


def _load_profiles():
    for p in (os.path.join(HERE, "brand_profiles_merged.json"),
              os.path.join(HERE, "..", "brand-report", "brand_profiles_merged.json")):
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f).get("brands", [])
    print("⚠️ brand_profiles_merged.json 없음 - 회사명으로만 검색")
    return []


def _match_profile(company, profiles):
    """회사명과 match_keywords 가 겹치는 프로필 (정확히 같은 키워드 우선, 다음은 가장 긴 겹침)"""
    c = company.lower()
    best, best_score = None, 0
    for p in profiles:
        for kw in p.get("match_keywords", []):
            k = kw.lower()
            if len(k) < 2:
                continue
            short = min(len(k), len(c))
            if k == c:
                score = 1000
            elif short >= 3 and (k.startswith(c) or c.startswith(k)):
                score = short
            elif short >= 4 and (k.endswith(c) or c.endswith(k)):   # 제주방송 ↔ KCTV제주방송 (이마트↔롯데하이마트 방지)
                score = short
            else:
                continue
            if score > best_score:
                best, best_score = p, score
    return best


def active_companies(db, today, days=OPERATOR_ACTIVE_DAYS):
    """ktoa_mvno_brand_in 최근 days 일 유입 실적 → {회사명: 유입합}"""
    since = (today - timedelta(days=days)).strftime("%Y-%m-%d")
    out = {}
    for d in db.collection("ktoa_mvno_brand_in").where("date", ">=", since).stream(timeout=180):
        x = d.to_dict()
        name = x.get("brand") or ""
        if not name or name in MNO_BRAND_CODES or name.startswith("폐업"):
            continue
        out[_company(name)] = out.get(_company(name), 0) + sum((x.get("inflows") or {}).values())
    return out


def build_operator_brands(db, today):
    """기존 사업자 데이터 → BRANDS 와 같은 형식의 사업자 설정 dict"""
    profiles = _load_profiles()
    try:
        from provider_map import PROVIDER_MAP
    except Exception:
        PROVIDER_MAP = {}
    companies = active_companies(db, today)
    ops = {}
    for company, inflow in sorted(companies.items(), key=lambda kv: -kv[1]):
        if inflow <= 0:
            continue
        prof = _match_profile(company, profiles)
        kws = list(dict.fromkeys((prof or {}).get("match_keywords", []) + [company]))
        nospace = lambda k: k.replace(" ", "")
        # 소비자가 쓰는 이름: '~모바일' 또는 사이트 수집 사업자명(provider_map). 법인명 꼴은 표시명에서 뺌
        consumer = [k for k in kws if (k in PROVIDER_MAP or nospace(k).endswith("모바일"))
                    and not LEGAL_RE.search(k)]
        display = (next((k for k in consumer if nospace(k).endswith("모바일")), None)
                   or (consumer[0] if consumer else None)
                   # 프로필 키워드는 보통 법인명 다음에 브랜드명 (앤알커뮤니케이션→앤텔레콤, 한국피엠오→밸류컴)
                   or (prof["match_keywords"][-1] if prof and len(prof["match_keywords"]) > 1 else company))
        if display in ops:   # 같은 프로필로 묶인 회사
            ops[display]["inflow"] += inflow
            continue
        strong = [k for k in kws if nospace(k).endswith("모바일") and len(nospace(k)) >= 4]
        # 통신 단어 동반 조건으로 쓰는 이름: 4글자 이상, 또는 provider_map 의 사업자명(프리티·모빙 등)
        # 3글자 이하 일반 단어(미디어·큰사람·KT엠·KB·토스)는 오탐이 많아 제외
        weak = [k for k in kws + [display] if k not in strong and (len(nospace(k)) >= 4 or k in PROVIDER_MAP
                                                                 or (k in (display, company) and len(k) >= 3))]
        weak = [k for k in dict.fromkeys(weak) if not (k.isascii() and len(nospace(k)) < 5)   # WELL·KORO·GME 등
                and not WEAK_EXCLUDE_RE.search(k)]
        query = display if nospace(display).endswith("모바일") else f"{display} 알뜰폰"
        ops[display] = dict(group="알뜰폰", queries=[query], company=company, inflow=inflow,
                            search=inflow >= OPERATOR_SEARCH_MIN_INFLOW,
                            strong=_alt(strong), weak=_alt(weak), must=None, need_kw=False, exclude="")
    return ops


def _alt(words):
    if not words:
        return None
    parts = sorted({re.escape(w).replace(r"\ ", r"\s?") for w in words}, key=len, reverse=True)
    return "|".join(parts)


# ══════════════════════════════════════════════════════════════════════════════
# 검색·파싱
# ══════════════════════════════════════════════════════════════════════════════

def _canon(url):
    m = re.search(r"https?://(?:m\.)?(blog|cafe)\.naver\.com/([^/?#]+)/(\d+)", url)
    return f"https://{m.group(1)}.naver.com/{m.group(2)}/{m.group(3)}" if m else url.split("?")[0]


def _author(url):
    m = re.search(r"https?://(blog|cafe)\.naver\.com/([^/?#]+)/", url)
    return f"{m.group(1)}:{m.group(2)}" if m else url


def _parse_date(text, now):
    m = DATE_RE.search(text)
    if not m:
        return None
    if m.group(1):
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    if m.group(0) == "어제":
        return (now - timedelta(days=1)).strftime("%Y-%m-%d")
    n, unit = int(m.group(4)), m.group(5)
    delta = {"분": timedelta(minutes=n), "시간": timedelta(hours=n), "일": timedelta(days=n),
             "주": timedelta(weeks=n)}[unit]
    return (now - delta).strftime("%Y-%m-%d")


def classify_kind(title, snippet):
    text = f"{title} {snippet}"
    if QUIZ_RE.search(text):
        return "퀴즈·앱테크"
    if PROMO_RE.search(text):
        return "판매·추천인"
    if NEWS_RE.search(text):
        return "기사 공유"
    return "일반"


def brand_match(cfg, title, snippet):
    """제목+요약에 브랜드가 실제로 언급됐는지. 반환: (매칭 여부, 제목에 있는지)"""
    text = f"{title} {snippet}"
    if cfg.get("exclude"):
        text = re.sub(cfg["exclude"], " ", text, flags=re.I)
    if cfg.get("must"):   # MNO 2nd 방식
        if not re.search(cfg["must"], text, re.I):
            return False, False
        if cfg["need_kw"] and not TELECOM_KW.search(re.sub(cfg["must"], " ", text, flags=re.I)):
            return False, False
        return True, bool(re.search(cfg["must"], title, re.I))
    # 사업자 방식: '~모바일'은 단독 인정, 나머지 이름은 통신 단어 동반
    for pat, need in ((cfg.get("strong"), False), (cfg.get("weak"), True)):
        if pat and re.search(pat, text, re.I):
            if need and not MVNO_CTX.search(re.sub(pat, " ", text, flags=re.I)):
                continue
            return True, bool(re.search(pat, title, re.I))
    return False, False


def parse_results(html_text, tab, now):
    """검색 결과 HTML → [{url,title,snippet,source_name,source_url,post_date}] (클래스명이 난독화돼 구조로 읽음)"""
    soup = BeautifulSoup(html_text, "html.parser")
    post_re = re.compile(TABS[tab])
    groups = {}
    for a in soup.find_all("a", href=post_re):
        url = _canon(a["href"])
        t = a.get_text(" ", strip=True)
        if not t or t == "새 창 열림" or t.startswith("http") or re.fullmatch(r"[\d,\s]+", t):
            continue
        groups.setdefault(url, []).append(a)
    rows = []
    for url, anchors in groups.items():
        title_a = anchors[0]
        title = re.sub(r"\s*새 창 열림$", "", title_a.get_text(" ", strip=True))
        snippet = " / ".join(re.sub(r"\s*새 창 열림$", "", x.get_text(" ", strip=True)) for x in anchors[1:])
        node, block = title_a, None
        for _ in range(8):
            node = node.parent
            if node is None:
                break
            if DATE_RE.search(node.get_text(" ", strip=True)):
                block = node
                break
        post_date, src_name, src_url = None, "", ""
        if block is not None:
            post_date = _parse_date(block.get_text(" ", strip=True), now)
            root_re = re.compile(r"https?://(?:m\.)?(blog|cafe)\.naver\.com/[^/?#]+/?$")
            for s in block.find_all("a", href=root_re):
                name = re.sub(r"\s*새 창 열림$", "", s.get_text(" ", strip=True))
                if name:
                    src_name, src_url = name, s["href"]
                    break
        rows.append(dict(url=url, title=title[:300], snippet=snippet[:1000], source_name=src_name[:100],
                         source_url=src_url[:200], post_date=post_date))
    return rows


class Fetcher:
    """네이버 검색 요청. 403/429 연속 3번이면 Blocked"""

    def __init__(self, sleep=1.2):
        self.sleep, self.requests, self.bad_streak = sleep, 0, 0

    def day(self, query, tab, day, now, sorts=("dd", "sim"), sim_if_full=False):
        out = {}
        for sort in sorts:
            url = (f"https://search.naver.com/search.naver?ssc=tab.{tab}.all&query={quote(query)}"
                   f"&nso=so%3A{sort}%2Cp%3Afrom{day:%Y%m%d}to{day:%Y%m%d}")
            r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "ko-KR"}, timeout=25)
            self.requests += 1
            time.sleep(self.sleep)
            if r.status_code != 200:
                print(f"  ⚠️ '{query}'/{tab} {day} {sort} HTTP {r.status_code}")
                if r.status_code in (403, 429):
                    self.bad_streak += 1
                    if self.bad_streak >= 3:
                        raise Blocked(f"HTTP {r.status_code} 연속 {self.bad_streak}회")
                continue
            self.bad_streak = 0
            rows = parse_results(r.text, tab, now)
            for x in rows:
                x["post_date"] = day.strftime("%Y-%m-%d")   # 하루 조회라 그 날짜가 작성일
                out.setdefault(x["url"], x)
            if sim_if_full and sort == "dd" and len(rows) >= 28:
                sorts = sorts + ("sim",)   # 하루 30건 상한을 채우면 정확도순도
        return out


def tag_posts(raw, all_brands, query_of):
    """검색어와 상관없이 모든 브랜드를 대조해 태그. 태그 없는 글은 버림"""
    items = {}
    for url, x in raw.items():
        tags, in_title = [], False
        for name, cfg in all_brands.items():
            ok, t = brand_match(cfg, x["title"], x["snippet"])
            if ok:
                tags.append(name)
                in_title = in_title or t
        if not tags:
            continue
        x = dict(x, brands=tags, brand=tags[0], query=query_of.get(url, ""),
                 kind=classify_kind(x["title"], x["snippet"]), in_title=in_title,
                 groups=sorted({all_brands[t]["group"] for t in tags}))
        items[url] = x
    return items


# ══════════════════════════════════════════════════════════════════════════════
# 저장·조회
# ══════════════════════════════════════════════════════════════════════════════

def _db():
    from google.cloud import firestore
    return firestore.Client(project=PROJECT_ID, database=DATABASE)


def save(db, items, now):
    col = db.collection(COLLECTION)
    ts = now.isoformat(timespec="seconds")
    new = 0
    for x in items:
        doc_id = hashlib.sha1(x["url"].encode()).hexdigest()[:20]
        ref = col.document(doc_id)
        snap = ref.get()
        data = dict(x, last_seen_at=ts)
        if snap.exists:
            prev = snap.to_dict() or {}
            data["first_seen_at"] = prev.get("first_seen_at", ts)
            data["post_date"] = prev.get("post_date") or x["post_date"]   # 처음 본 날짜 기준 유지
            data["brands"] = sorted(set(prev.get("brands") or [prev.get("brand")]) | set(x["brands"]) - {None})
            data["groups"] = sorted(set(prev.get("groups") or ["MNO 2nd"]) | set(x["groups"]))
        else:
            data["first_seen_at"] = ts
            new += 1
        ref.set(data)
    return new


def load_day(db, day):
    """post_date 가 day(YYYY-MM-DD) 인 글"""
    return [d.to_dict() for d in db.collection(COLLECTION).where("post_date", "==", day).stream(timeout=120)]


# ══════════════════════════════════════════════════════════════════════════════
# 바이럴 판정·리포트
# ══════════════════════════════════════════════════════════════════════════════

def day_stats(docs):
    """브랜드별 {all, spont, authors, blog, cafe, posts(자발)}"""
    st = {}
    for d in docs:
        for b in d.get("brands") or [d.get("brand")]:
            if not b:
                continue
            k = st.setdefault(b, {"all": 0, "spont": 0, "authors": set(), "blog": 0, "cafe": 0, "posts": []})
            k["all"] += 1
            if d.get("kind", "일반") == "일반":
                k["spont"] += 1
                k["authors"].add(_author(d.get("url", "")))
                k[d.get("tab", "blog")] = k.get(d.get("tab", "blog"), 0) + 1
                k["posts"].append(d)
    return st


def detect_viral(st, baseline):
    """baseline: {brand: [자발 건수, ...]} (그 브랜드를 수집한 직전 날들)"""
    out = []
    for b, k in st.items():
        n, authors = k["spont"], len(k["authors"])
        if n < VIRAL_MIN_POSTS or authors < VIRAL_MIN_AUTHORS:
            continue
        hist = baseline.get(b, [])
        avg = sum(hist) / len(hist) if hist else None
        if len(hist) >= BASELINE_MIN_DAYS and n < VIRAL_RATIO * max(avg, 1.0):
            continue
        out.append(dict(brand=b, n=n, authors=authors, avg=avg, hist_days=len(hist), **{
            "blog": k["blog"], "cafe": k["cafe"], "all": k["all"], "posts": k["posts"]}))
    out.sort(key=lambda v: -(v["n"] / max(v["avg"] or 1.0, 1.0)))
    return out


_STOP = set("알뜰폰 요금제 후기 추천 정리 가입 개통 방법 비교 사용 사용기 이유 진짜 그리고 너무 이번 요즘 무엇 어떻게 "
            "모바일 유심 데이터 통신사 무제한 번호이동 월 원 및 더 등 저 제 그 이 것 수 한 할 좀".split())


def _top_words(posts, brand, n=4):
    c = {}
    brand_l = brand.lower()
    for p in posts:
        for w in set(re.findall(r"[가-힣A-Za-z0-9+]{2,}", p.get("title", ""))):
            wl = w.lower()
            if wl in _STOP or wl in brand_l or brand_l in wl or wl.isdigit():
                continue
            c[w] = c.get(w, 0) + 1
    return [w for w, k in sorted(c.items(), key=lambda kv: -kv[1]) if k >= 2][:n]


def build_viral_report(day, virals, top_n=3):
    esc = html.escape
    d = datetime.strptime(day, "%Y-%m-%d")
    lines = [f"🔥 <b>네이버 블로그·카페 바이럴 감지</b> ({d.month}/{d.day})", ""]
    for v in virals:
        base = f"7일 평균 {v['avg']:.1f}건" if v["hist_days"] >= BASELINE_MIN_DAYS else "기준선 쌓는 중"
        lines.append(f"• <b>{esc(v['brand'])}</b> 자발 글 {v['n']}건 · 작성자 {v['authors']}곳 ({base})")
        lines.append(f"   블로그 {v['blog']} · 카페 {v['cafe']}")
        words = _top_words(v["posts"], v["brand"])
        if words:
            lines.append(f"   많이 나온 말: {esc(', '.join(words))}")
        posts = sorted(v["posts"], key=lambda x: (x.get("tab") != "cafe", not x.get("in_title")))
        seen = set()
        shown = 0
        for x in posts:
            a = _author(x.get("url", ""))
            if a in seen:   # 같은 작성자 글은 1개만
                continue
            seen.add(a)
            src = f" · {esc(x.get('source_name', '')[:14])}" if x.get("source_name") else ""
            lines.append(f"   - [{'카페' if x.get('tab') == 'cafe' else '블로그'}{src}] "
                         f"<a href=\"{esc(x['url'], quote=True)}\">{esc(x.get('title', '')[:45])}</a>")
            shown += 1
            if shown >= top_n:
                break
        lines.append("")
    lines.append(f"※ 기준: 자발 글(퀴즈·앱테크·판매·추천인·기사 공유 제외) {VIRAL_MIN_POSTS}건↑ · 작성자 {VIRAL_MIN_AUTHORS}곳↑ · "
                 f"7일 평균 {VIRAL_RATIO:g}배↑")
    return "\n".join(lines)


def build_brand_summary(day, docs, prev_docs, top_brand="냅냅", top_n=5):
    """v1.1 브랜드별 요약 (--summary-mode brands). MNO 2nd 브랜드만"""
    esc = html.escape
    docs = [x for x in docs if "MNO 2nd" in (x.get("groups") or ["MNO 2nd"])]
    prev_docs = [x for x in prev_docs if "MNO 2nd" in (x.get("groups") or ["MNO 2nd"])]

    def count(rows):
        c = {}
        for d in rows:
            for b in d.get("brands") or [d.get("brand")]:
                if b not in BRANDS:
                    continue
                k = c.setdefault(b, {"blog": 0, "cafe": 0, "일반": 0, "퀴즈·앱테크": 0, "기사 공유": 0, "all": 0})
                k[d.get("tab", "blog")] = k.get(d.get("tab", "blog"), 0) + 1
                k[d.get("kind", "일반")] = k.get(d.get("kind", "일반"), 0) + 1
                k["all"] += 1
        return c

    cur, prev = count(docs), count(prev_docs)
    d = datetime.strptime(day, "%Y-%m-%d")
    lines = [f"🟢 <b>네이버 블로그·카페 MNO 2nd 브랜드 언급</b> ({d.month}/{d.day})", ""]
    if not cur:
        lines.append("언급 글 없음")
    for brand in sorted(cur, key=lambda b: -cur[b]["all"]):
        k, p = cur[brand], prev.get(brand, {}).get("all", 0)
        diff = k["all"] - p
        arrow = f"▲{diff}" if diff > 0 else (f"▼{-diff}" if diff < 0 else "-")
        extra = " · ".join(f"{name} {k[name]}" for name in ("퀴즈·앱테크", "기사 공유") if k.get(name))
        lines.append(f"• <b>{esc(brand)}</b> {k['all']}건 (전날 {p}, {arrow}) — 블로그 {k['blog']} · 카페 {k['cafe']}")
        lines.append(f"   자발 {k['일반']}" + (f" / {extra}" if extra else ""))
    tops = [x for x in docs if top_brand in (x.get("brands") or []) and x.get("kind") == "일반"]
    tops.sort(key=lambda x: (x.get("tab") != "cafe", not x.get("in_title")))
    if tops:
        lines += ["", f"📝 <b>{esc(top_brand)} 자발 글</b> (카페 우선, {min(top_n, len(tops))}/{len(tops)})"]
        for x in tops[:top_n]:
            src = f" · {esc(x.get('source_name', '')[:18])}" if x.get("source_name") else ""
            lines.append(f"- [{'카페' if x.get('tab') == 'cafe' else '블로그'}{src}] "
                         f"<a href=\"{esc(x['url'], quote=True)}\">{esc(x.get('title', '')[:50])}</a>")
    lines += ["", "※ 자발 = 퀴즈·앱테크(이벤트 정답글)·기사 공유 제외. 조회수는 네이버 검색에 없어 건수만"]
    return "\n".join(lines)


def baseline_for(db, day, days=BASELINE_DAYS):
    """naver_viral_daily 의 직전 days 일. {brand: [자발 건수...]} (그날 수집 대상이었던 브랜드만)"""
    d0 = datetime.strptime(day, "%Y-%m-%d")
    base = {}
    for i in range(1, days + 1):
        key = (d0 - timedelta(days=i)).strftime("%Y-%m-%d")
        snap = db.collection(DAILY_COLLECTION).document(key).get()
        if not snap.exists:
            continue
        x = snap.to_dict() or {}
        counts = x.get("spont") or {}
        for b in x.get("tracked") or []:
            base.setdefault(b, []).append(int(counts.get(b, 0)))
    return base


def viral_for_day(db, day, tracked, write=True):
    st = day_stats(load_day(db, day))
    virals = detect_viral(st, baseline_for(db, day))
    if write:
        db.collection(DAILY_COLLECTION).document(day).set({
            "date": day, "tracked": sorted(tracked),
            "spont": {b: k["spont"] for b, k in st.items()},
            "all": {b: k["all"] for b, k in st.items()},
            "authors": {b: len(k["authors"]) for b, k in st.items()},
            "viral": [v["brand"] for v in virals],
            "updated_at": datetime.now(KST).isoformat(timespec="seconds"),
        })
    return virals


def send_telegram(text):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("NAVER_SUMMARY_CHAT_ID", "")
    if not (token and chat):
        print("⚠️ TELEGRAM_BOT_TOKEN / NAVER_SUMMARY_CHAT_ID 없음 - 미발송")
        return False
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True},
                      timeout=60)
    print(f"📨 발송 HTTP {r.status_code}")
    return r.status_code == 200


# ══════════════════════════════════════════════════════════════════════════════

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d_from", help="YYYY-MM-DD (MNO 2nd·일반 검색어 시작일, 기본: 오늘-2일)")
    ap.add_argument("--days", type=int, default=3, help="MNO 2nd·일반 검색어 조회 일수")
    ap.add_argument("--op-days", type=int, default=2, help="사업자 검색어 조회 일수")
    ap.add_argument("--brands", default=",".join(BRANDS), help="MNO 2nd 브랜드 (빈 값이면 생략)")
    ap.add_argument("--no-operators", action="store_true")
    ap.add_argument("--no-generic", action="store_true")
    ap.add_argument("--operators-only", action="store_true", help="사업자 목록·검색어만 출력")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--summary", action="store_true", help="수집 후 전날 바이럴 리포트 발송 (09:20 회차)")
    ap.add_argument("--summary-mode", choices=("viral", "brands"), default="viral")
    ap.add_argument("--summary-preview", metavar="YYYY-MM-DD", help="수집 없이 그날 리포트를 출력만")
    ap.add_argument("--rebuild-daily", nargs=2, metavar=("FROM", "TO"),
                    help="저장된 글로 naver_viral_daily 기준선을 다시 만듦 (첫 배포 때 --op-days 8 수집 뒤 1회)")
    a = ap.parse_args()
    now = datetime.now(KST)
    db = _db()

    mno = {b: BRANDS[b] for b in a.brands.split(",") if b in BRANDS}
    ops = {} if a.no_operators else build_operator_brands(db, now.date())
    for b in list(ops):
        if b in mno:   # 이름 충돌 방지
            ops.pop(b)
    all_brands = {**mno, **ops}

    if a.operators_only:
        for name, cfg in ops.items():
            q = cfg['queries'][0] if cfg['search'] else '(대조만)'
            print(f"{name:12s} 회사={cfg['company']:12s} 유입30일={cfg['inflow']:6d} 검색='{q}' "
                  f"단독={cfg['strong']} 동반={cfg['weak']}")
        print(f"사업자 {len(ops)}곳")
        return

    if a.rebuild_daily:
        d = datetime.strptime(a.rebuild_daily[0], "%Y-%m-%d")
        end = datetime.strptime(a.rebuild_daily[1], "%Y-%m-%d")
        while d <= end:   # 날짜 순서대로 (앞 날짜가 뒤 날짜의 기준선)
            day = d.strftime("%Y-%m-%d")
            virals = viral_for_day(db, day, all_brands, write=not a.dry_run)
            print(day, "바이럴:", ", ".join(f"{v['brand']}({v['n']})" for v in virals) or "없음")
            d += timedelta(days=1)
        return

    if a.summary_preview:
        day = a.summary_preview
        if a.summary_mode == "brands":
            prev = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
            print(build_brand_summary(day, load_day(db, day), load_day(db, prev)))
            return
        virals = viral_for_day(db, day, all_brands, write=False)
        print(build_viral_report(day, virals) if virals else f"{day} 바이럴 없음")
        return

    d_to = now.date()
    d_from = (datetime.strptime(a.d_from, "%Y-%m-%d").date() if a.d_from
              else d_to - timedelta(days=a.days - 1))
    op_from = d_to - timedelta(days=a.op_days - 1)
    jobs = []   # (query, days, sorts, sim_if_full)
    for b, cfg in mno.items():
        jobs += [(q, d_from, ("dd", "sim"), False) for q in cfg["queries"]]
    if not a.no_generic:
        jobs += [(q, d_from, ("dd", "sim"), False) for q in GENERIC_QUERIES]
    for b, cfg in ops.items():
        if cfg["search"]:
            jobs += [(q, op_from, ("dd",), True) for q in cfg["queries"]]
    print(f"🔎 네이버 블로그·카페 수집 {d_from} ~ {d_to} | MNO 2nd {len(mno)} · "
          f"사업자 {len(ops)}(검색 {sum(c['search'] for c in ops.values())}) · "
          f"일반 {0 if a.no_generic else len(GENERIC_QUERIES)} → 검색어 {len(jobs)}개")

    fetcher, raw, query_of, blocked = Fetcher(), {}, {}, None
    try:
        for q, start, sorts, sim_if_full in jobs:
            got = 0
            for tab in TABS:
                day = start
                while day <= d_to:
                    rows = fetcher.day(q, tab, day, now, sorts=sorts, sim_if_full=sim_if_full)
                    for u, x in rows.items():
                        x["tab"] = tab
                        raw.setdefault(u, x)
                        query_of.setdefault(u, q)
                    got += len(rows)
                    day += timedelta(days=1)
            print(f"  '{q}': 결과 {got}")
    except Blocked as e:
        blocked = str(e)
        print(f"⛔ 네이버 차단 의심으로 남은 검색 중단: {blocked}")
    items = tag_posts(raw, all_brands, query_of)
    print(f"요청 {fetcher.requests}회 · 결과 {len(raw)}건 → 태그 {len(items)}건")

    by = {}
    for x in items.values():
        for b in x["brands"]:
            k = (b, x["kind"])
            by[k] = by.get(k, 0) + 1
    for k in sorted(by, key=lambda k: -by[k])[:60]:
        print(f"  {k[0]:12s} {k[1]:8s} {by[k]}")

    if a.dry_run:
        shown = {}
        for x in items.values():
            k = x["brand"]
            shown[k] = shown.get(k, 0) + 1
            if shown[k] <= 4:
                print("   ", x["post_date"], ",".join(x["brands"]), x["tab"], x["kind"], "|",
                      x["source_name"][:16], "|", x["title"][:60])
        yday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        st = day_stats([x for x in items.values() if x["post_date"] == yday])
        virals = detect_viral(st, baseline_for(db, yday))
        print("\n[전날 바이럴 미리보기 - 이번 수집분만, 기준선은 Firestore]")
        print(build_viral_report(yday, virals) if virals else "없음")
        return

    new = save(db, list(items.values()), now)
    print(f"✅ 저장 {len(items)}건 (신규 {new}건) → Firestore {COLLECTION}")
    if a.summary:
        day = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        if a.summary_mode == "brands":
            prev = (now - timedelta(days=2)).strftime("%Y-%m-%d")
            send_telegram(build_brand_summary(day, load_day(db, day), load_day(db, prev)))
            return
        virals = viral_for_day(db, day, all_brands)
        if virals:
            send_telegram(build_viral_report(day, virals))
        else:
            print(f"{day} 바이럴 없음 - 미발송")
    if blocked:
        print(f"⚠️ 이번 실행은 일부만 수집됨 ({blocked})")


if __name__ == "__main__":
    main()
