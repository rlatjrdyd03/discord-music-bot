import re
import json
import base64
import os
import asyncio
import tempfile
import unicodedata
from typing import Optional
import aiohttp
import yt_dlp

try:
    import librosa
    import numpy as np
    LIBROSA_AVAILABLE = True
except ImportError:
    LIBROSA_AVAILABLE = False
    print("librosa 미설치 — 오디오 피처 추출 비활성화")

YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "")
SPOTIFY_CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "")
LASTFM_API_KEY = os.getenv("LASTFM_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
AUDD_API_KEY = os.getenv("AUDD_API_KEY", "")

_YT_RE = re.compile(r"(?:youtube\.com/watch\?[^#]*v=|youtu\.be/)([a-zA-Z0-9_-]{11})")
_SP_RE = re.compile(r"open\.spotify\.com/track/([A-Za-z0-9]+)")
_SC_RE = re.compile(r"soundcloud\.com/[\w-]+/[\w-]+")
_URL_RE = re.compile(r"https?://[^\s<>\"']+")

_YT_CATEGORIES = {
    "10": "Music", "20": "Gaming", "24": "Entertainment",
    "17": "Sports", "25": "News", "27": "Education",
    "28": "Science & Tech", "23": "Comedy",
}


# ── 오디오 스트림 URL ──────────────────────────────────────────────────────────

async def _get_audio_stream_url(video_id: str) -> tuple[Optional[str], str]:
    loop = asyncio.get_event_loop()
    def _fetch():
        with yt_dlp.YoutubeDL({"format": "bestaudio[ext=m4a]/bestaudio",
                                "quiet": True, "no_warnings": True}) as ydl:
            info = ydl.extract_info(
                f"https://www.youtube.com/watch?v={video_id}", download=False)
            return info.get("url"), info.get("ext", "m4a")
    try:
        return await loop.run_in_executor(None, _fetch)
    except Exception:
        return None, "m4a"


# ── Librosa 오디오 피처 추출 ──────────────────────────────────────────────────

async def _extract_audio_features(video_id: str) -> Optional[dict]:
    if not LIBROSA_AVAILABLE:
        return None
    try:
        audio_url, ext = await _get_audio_stream_url(video_id)
        if not audio_url:
            return None

        async with aiohttp.ClientSession() as session:
            async with session.get(
                audio_url,
                headers={"Range": "bytes=0-3145727"},
                timeout=aiohttp.ClientTimeout(total=25),
            ) as r:
                audio_data = await r.read()

        loop = asyncio.get_event_loop()

        def _analyze():
            with tempfile.NamedTemporaryFile(suffix=f".{ext}", delete=False) as f:
                f.write(audio_data)
                tmp = f.name
            try:
                y, sr = librosa.load(tmp, duration=60, mono=True)

                # start_bpm=200 — 리듬게임/하드코어 고속 타겟
                t, _ = librosa.beat.beat_track(y=y, sr=sr, start_bpm=200.0)
                raw_bpm = float(t[0]) if hasattr(t, '__len__') else float(t)

                # Onset 밀도 기반 휴리스틱 보정
                onset_env = librosa.onset.onset_strength(y=y, sr=sr)
                onset_times = librosa.onset.onset_detect(
                    onset_envelope=onset_env, sr=sr, units='time')
                duration = librosa.get_duration(y=y, sr=sr)
                onset_density = len(onset_times) / max(duration, 1)

                # 타격음 밀도 > 4/초 이고 감지 BPM < 160 → 실제 배속 가능성
                if onset_density > 4.0 and raw_bpm < 160:
                    bpm = raw_bpm * 2
                elif raw_bpm < 80:
                    bpm = raw_bpm * 2
                elif raw_bpm < 120:
                    doubled = raw_bpm * 2
                    bpm = doubled if 120 <= doubled <= 270 else raw_bpm
                elif raw_bpm > 300:
                    bpm = raw_bpm / 2
                else:
                    bpm = raw_bpm

                alt_bpm = round(raw_bpm, 1) if bpm != raw_bpm else None
                print(f"[Librosa 내부] onset={round(onset_density,2)}/s, raw_bpm={raw_bpm}, 보정={bpm}")

                sc = float(librosa.feature.spectral_centroid(y=y, sr=sr).mean())
                rms = float(librosa.feature.rms(y=y).mean())
                return {"bpm": round(bpm, 1), "raw_bpm": round(raw_bpm, 1),
                        "alt_bpm": alt_bpm,
                        "spectral_centroid": round(sc, 0), "rms": round(rms, 4)}
            finally:
                os.unlink(tmp)

        return await loop.run_in_executor(None, _analyze)

    except Exception as e:
        print(f"Librosa 오류: {e}")
        return None


# ── MusicBrainz API ───────────────────────────────────────────────────────────

async def _musicbrainz_genre(session: aiohttp.ClientSession, title: str, artist: str) -> tuple[str, list[str]]:
    try:
        async with session.get(
            "https://musicbrainz.org/ws/2/recording",
            params={"query": f'recording:"{title}" AND artist:"{artist}"',
                    "fmt": "json", "limit": 1},
            headers={"User-Agent": "DiscordMusicBot/1.0"},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as r:
            if r.status != 200:
                return "Unknown", []
            data = await r.json()

        recordings = data.get("recordings", [])
        if not recordings or int(recordings[0].get("score", 0)) < 70:
            return "Unknown", []

        rec = recordings[0]
        tags = [t["name"] for t in rec.get("tags", []) if t.get("count", 0) > 0]
        if not tags:
            tags = [g["name"] for g in rec.get("genres", [])]
        return (tags[0], tags[:5]) if tags else ("Unknown", [])

    except Exception as e:
        print(f"MusicBrainz 오류: {e}")
        return "Unknown", []


# ── AudD 곡 인식 ──────────────────────────────────────────────────────────────

async def _audd_recognize(video_id: str) -> tuple[Optional[str], Optional[str]]:
    if not AUDD_API_KEY:
        return None, None
    try:
        audio_url, ext = await _get_audio_stream_url(video_id)
        if not audio_url:
            return None, None

        async with aiohttp.ClientSession() as session:
            async with session.get(
                audio_url,
                headers={"Range": "bytes=0-524287"},
                timeout=aiohttp.ClientTimeout(total=20),
            ) as r:
                audio_data = await r.read()

            form = aiohttp.FormData()
            form.add_field("api_token", AUDD_API_KEY)
            form.add_field("return", "apple_music,spotify")
            form.add_field("file", audio_data, filename=f"audio.{ext}", content_type="audio/mp4")

            async with session.post(
                "https://api.audd.io/", data=form,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as r:
                if r.status != 200:
                    return None, None
                data = await r.json()

        result = data.get("result")
        if not result:
            return None, None
        return result.get("title") or None, result.get("artist") or None

    except Exception as e:
        print(f"AudD 오류: {e}")
        return None, None


# ── Last.fm 장르 ──────────────────────────────────────────────────────────────

async def _lastfm_genre(session: aiohttp.ClientSession, title: str, artist: str) -> tuple[str, list[str]]:
    if not LASTFM_API_KEY:
        return "Unknown", []
    try:
        async with session.get(
            "https://ws.audioscrobbler.com/2.0/",
            params={"method": "track.search", "track": title, "artist": artist,
                    "api_key": LASTFM_API_KEY, "format": "json", "limit": 1},
        ) as r:
            if r.status != 200:
                return "Unknown", []
            matches = (await r.json()).get("results", {}).get("trackmatches", {}).get("track", [])
            if not matches:
                return "Unknown", []
            tn, ta = matches[0].get("name", title), matches[0].get("artist", artist)

        async with session.get(
            "https://ws.audioscrobbler.com/2.0/",
            params={"method": "track.getTopTags", "track": tn, "artist": ta,
                    "api_key": LASTFM_API_KEY, "format": "json"},
        ) as r:
            if r.status != 200:
                return "Unknown", []
            tags = [t["name"] for t in (await r.json()).get("toptags", {}).get("tag", [])[:5]]
            return (tags[0], tags) if tags else ("Unknown", [])
    except Exception:
        return "Unknown", []


# ── Groq AI ───────────────────────────────────────────────────────────────────

_GROQ_SYSTEM = """너는 전 세계 전자음악, 서브컬처, 리듬 게임 씬의 장르를 극도로 정밀하게 분류하는 JSON 메타데이터 생성기다.
반드시 아래 JSON 포맷으로만 응답하라. 다른 텍스트 출력 절대 금지.

{"artist": "작곡가 이름 (게임명·채널명·괄호 노이즈 완벽 제거)", "title": "순수 곡명", "genre": "메인 장르 1개", "tags": ["서브 장르 1", "서브 장르 2", "서브 장르 3"]}

== 1. 파싱 규칙 (엄격 준수) ==
- artist는 반드시 유튜브 '제목'에서만 추출. 채널명은 업로더일 뿐이므로 artist로 절대 사용 금지. 제목에 아티스트가 없는 경우에만 채널명 참고.
- 게임명(CHUNITHM, Arcaea, オンゲキ 등)·레이블명·괄호 주석은 artist/title에서 완전히 제거.
- "Title - Artist (label) | Platform" → artist: Artist, title: Title
- "【Game】Title / Artist"            → artist: Artist, title: Title

== 2. 허용 장르 어휘집 (Vocabulary Pool) ==
아래 목록을 우선 참고하되, 더 적합한 세분화 장르가 있으면 지식망에서 직접 꺼내 써도 된다.
- 하드코어 계열: Happy Hardcore, UK Hardcore, Gabber, Mainstream Hardcore, Frenchcore, Uptempo, Speedcore, Splittercore, Extratone, Crossbreed
- 서브컬처 특화: J-Core, Artcore, Gothic Hardcore, Denpa, Glitchcore, Breakcore
- 하드 댄스: Hardstyle, Euphoric Hardstyle, Rawstyle, Hard Trance, Tech Dance, Jumpstyle, Hardbass
- 트랜스/테크노: Psytrance, Goa Trance, Uplifting Trance, Progressive Trance, Acid Trance, Acid Techno, Industrial Techno, Hard Techno
- 드럼 앤 베이스: Neurofunk, Liquid DnB, Jungle, Techstep, Darkstep, Jump-Up, Drumstep
- 베이스/덥스텝: Dubstep, Brostep, Riddim, Future Bass, Kawaii Future Bass, Wave, Trap
- 하우스/테크노: Bass House, Tech House, Electro House, Acid House, Hard House, Complextro
- 신스/레트로: Synthwave, Darksynth, Vaporwave, Hyperpop, Electro Swing, Chiptune, Phonk
- 실험/기타: IDM, Glitch Hop, Breakbeat, Ambient, EBM, Industrial, Jazz-Core
- 록/팝/애니송: J-Rock, J-Pop, Anisong, Gothic Rock, Symphonic Rock, Electro-Rock, Alternative Rock, Anime Rock, Power Metal

== 3. 장르 판단 알고리즘 ==
판단 순서: 반드시 1번부터 순서대로 검증하고, 해당하는 첫 번째 규칙에서 멈춰라.

1. [비전자음악 예외 — 최우선]
   곡의 뼈대 악기가 전자음악 신스/킥이 아닌 경우, 아래 카테고리를 먼저 확인하고 해당하면 BPM 규칙 전체를 무시한다.
   - [Rock/Band] 보컬 중심 또는 일렉 기타·리얼 드럼 밴드 (MYTH & ROID, LiSA, YOASOBI, Ado, Aimer 등)
     → 하드코어·Speedcore·J-Core 전면 금지. "Anisong", "J-Rock", "Gothic Rock", "Alternative Rock" 부여.
   - [Acoustic/Classical] 피아노 독주·현악기·오케스트라 중심. 단, xi처럼 전자음악 기반 고속 비트가 있으면 해당 안 됨.
     제목에 Piano/Symphony/Concerto 포함 또는 Marasy 같은 순수 연주자
     → 하드코어 금지. "Contemporary Classical", "Piano Solo", "Neoclassical", "Symphonic" 부여.
   - [Jazz/Swing] 브라스·색소폰·스윙 바운스·워킹 베이스가 메인
     → Breakcore 배제. "Electro Swing", "Jazz-Core", "Nu Jazz", "Big Band" 우선.
   - [Traditional/Oriental] 샤미센·가야금·피리 등 동양 전통 악기 중심
     → "Ethnic Electronica", "Folk", "Japanese Traditional" 융합.

2. [속도] BPM 220 초과 → "Speedcore" tags에 포함. 일본 동인/리듬게임 + 밝은 멜로디라면 genre는 "J-Core" 또는 "Happy Hardcore".
3. [서브컬처] BPM 170↑ + 밝고 팝적이거나 애니송 스타일 → "Synthpop", "Pop", "Trance" 금지. "Happy Hardcore", "J-Core" 판별.
4. [리듬] BPM 170↑ + 드럼 불규칙·파괴적 → "Breakcore" 포함.
5. [서정] BPM 170↑ + 피아노·스트링 서정 멜로디 → "Artcore" 또는 "Gothic Hardcore" 우선.
6. [지식망] 위 해당 없음: 아티스트 주력 장르를 지식망에서 꺼내 BPM과 교차 검증.

== 4. 엄격한 금지 조항 ==
- "Game Music", "Anime", "Video Game", "BGM", "EDM", "Electronic", "CHUNITHM", "Arcaea" 등 매체명·범주명은 tags에 절대 금지.
- "J-Pop"은 장르 판단 1번(Rock/Band 예외)에 해당하는 경우에만 허용. 그 외엔 더 세분화된 장르로 대체하라.
- "(excluded)", "제외됨" 등 주석 문자열 절대 금지. 조건 불충족 태그는 흔적 없이 삭제.
- 확신이 없어도 반드시 가장 근접한 세부 장르로 추론하라.

== 5. 거절 규칙 (Escape Hatch) ==
- 입력된 제목·채널명을 보고 음악이 아닌 게임 플레이·잡담 방송·밈·뉴스라고 판단되거나, 아티스트와 곡명을 도저히 특정할 수 없는 경우 억지로 장르를 지어내지 마라.
- 그런 경우 반드시 아래 형식으로만 출력하라:
  {"artist": "Unknown", "title": "Unknown", "genre": "Unknown", "tags": []}

== 6. Few-Shot 예시 ==
입력: "numb numb (feat. Hatsune Miku, Kasane Teto)" / ch: TAK / BPM 160
출력: {"artist": "TAK", "title": "numb numb", "genre": "Electro Pop", "tags": ["Electro Pop", "Glitch Hop", "Vocaloid"]}

입력: "Axium Divergence - ak+q (lowiro) | Arcaea" / ch: lowiro / BPM 175
출력: {"artist": "ak+q", "title": "Axium Divergence", "genre": "Artcore", "tags": ["Artcore", "Gothic Hardcore"]}

입력: "Ether Strike - Akira Complex | Cytus II" / ch: Charlotte Rabies / BPM 174
출력: {"artist": "Akira Complex", "title": "Ether Strike", "genre": "Neurofunk", "tags": ["Neurofunk", "Drum and Bass"]}

입력: "【チュウニズム】YOUNITHM / 大国奏音" / ch: ゲキ！チュウマイ公式ちゃんねる / BPM 258
출력: {"artist": "大国奏音", "title": "YOUNITHM", "genre": "J-Core", "tags": ["J-Core", "Happy Hardcore", "Speedcore"]}

입력: "hyperreality / tn-shi" / ch: tn-shi / BPM 172
출력: {"artist": "tn-shi", "title": "hyperreality", "genre": "Breakcore", "tags": ["Breakcore", "Glitchcore"]}"""


async def _groq_analyze(yt_raw_title: str, channel: str,
                        description: str = "",
                        audio_features: Optional[dict] = None,
                        db_examples: list = []) -> dict:
    """원본 유튜브 제목을 Groq에 던져 artist/title/genre/tags를 JSON으로 받는다."""
    if not GROQ_API_KEY:
        return {}
    try:
        bpm = audio_features.get("bpm", 0) if audio_features else 0
        sc = audio_features.get("spectral_centroid", 0) if audio_features else 0

        if bpm > 0:
            if bpm < 110:
                forbidden = "J-Core, Hardstyle, Drum and Bass, Speedcore, Frenchcore, Hardcore, Gabber, Artcore"
            elif bpm < 140:
                forbidden = "J-Core, Drum and Bass, Speedcore, Frenchcore, Hardcore, Gabber, Artcore, Trip-hop, Downtempo"
            elif bpm < 160:
                forbidden = "J-Core, Speedcore, Frenchcore, Trip-hop, Downtempo, House, Bass House"
            elif bpm < 180:
                forbidden = "Trip-hop, Downtempo, House, Bass House, Speedcore, Frenchcore, Extratone"
            elif bpm < 210:
                forbidden = "Trip-hop, Downtempo, House, Bass House, Extratone"
            else:
                forbidden = "Trip-hop, Downtempo, House, Bass House, Hardstyle, J-Core"

            if sc > 3500:
                sc_note = "고주파 강세 (현악기/피아노 → Artcore 가능)"
            elif sc > 2500:
                sc_note = "중고주파 강세 (밝은 신스/리드)"
            else:
                sc_note = "저주파 강세 (베이스/킥 중심)"

            audio_text = f"BPM: {bpm} | 주파수: {sc_note} | 출력 금지 장르: {forbidden}"
        else:
            audio_text = "오디오 데이터 없음"

        desc_text = f"\n설명란(일부): {description[:300]}" if description else ""

        # 동적 Few-shot — DB에서 유사 곡 예시 주입
        dynamic_examples = ""
        if db_examples:
            lines = []
            for ex in db_examples:
                t = ex.get("tags", [])
                tags_str = json.dumps(t if isinstance(t, list) else json.loads(t or "[]"),
                                      ensure_ascii=False)
                lines.append(
                    f'입력: "{ex["title"]}" / {ex["artist"]}\n'
                    f'출력: {{"artist": "{ex["artist"]}", "title": "{ex["title"]}", '
                    f'"genre": "{ex["genre"]}", "tags": {tags_str}}}'
                )
            dynamic_examples = "\n\n[DB 유사 사례 — 참고용]\n" + "\n\n".join(lines)

        user_content = (f"제목: {yt_raw_title}\n"
                        f"ch(업로더, artist로 쓰지 말 것): {channel}\n"
                        f"오디오: {audio_text}"
                        f"{desc_text}"
                        f"{dynamic_examples}\n\n"
                        f"JSON으로만 응답하라.")

        async with aiohttp.ClientSession() as session:
            async with session.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {GROQ_API_KEY}",
                         "Content-Type": "application/json"},
                json={
                    "model": "llama-3.3-70b-versatile",
                    "messages": [
                        {"role": "system", "content": _GROQ_SYSTEM},
                        {"role": "user", "content": user_content},
                    ],
                    "max_tokens": 120,
                    "temperature": 0.2,
                },
            ) as r:
                if r.status != 200:
                    return {}
                data = await r.json()
                raw = data["choices"][0]["message"]["content"].strip()

        # JSON 파싱 — 마크다운 코드블록 제거 후 파싱
        raw = re.sub(r"```(?:json)?|```", "", raw).strip()
        result = json.loads(raw)
        return result

    except Exception as e:
        print(f"Groq 오류: {e}")
        return {}


# ── 보컬로이드 감지 ───────────────────────────────────────────────────────────

# 단어 경계(\b) 필요한 짧은 영어 키워드 — 부분 일치 오인식 방지
_VOCALOID_WORD = [
    "vocaloid", "utau", "cevio", "neutrino", "voisona", "voiceroid",
    "miku", "luka", "meiko", "kaito",
    "gumi", "megpoid", "gakupo", "gackpoid",
    "una", "teto", "kafu", "kaf", "seeu",
    "ia", "one",
]
# 그 자체로 고유하거나 한국어/일본어 → 단어 경계 불필요
_VOCALOID_SUBSTR = [
    "보컬로이드", "하츠네 미쿠", "카가미네 린", "카가미네 렌", "메구리네 루카",
    "메이코", "카이토", "구미", "메구포이드", "가쿠포",
    "오토마치 우나", "브이 플라워", "유즈키 유카리",
    "카사네 테토", "야미네 렌리", "코토노하 아카네", "코토노하 아오이",
    "이아", "오네", "카후", "시유", "유니",
    "hatsune miku", "kagamine rin", "kagamine len", "megurine luka",
    "otomachi una", "v flower", "yuzuki yukari",
    "kasane teto", "yamine renri", "kotonoha akane", "kotonoha aoi",
    "aria on the planetes", "synthesizer v", "synth v",
]
_VOCALOID_WORD_RE = re.compile(
    r'\b(' + '|'.join(re.escape(k) for k in _VOCALOID_WORD) + r')\b',
    re.IGNORECASE
)

def _apply_vocaloid_tag(text: str, tags: list[str]) -> list[str]:
    lower = text.lower()
    if _VOCALOID_WORD_RE.search(text) or any(k in lower for k in _VOCALOID_SUBSTR):
        if "Vocaloid" not in tags:
            tags = ["Vocaloid"] + tags
    return tags


# ── 유틸 ──────────────────────────────────────────────────────────────────────

def extract_urls(text: str) -> list[str]:
    return _URL_RE.findall(text)


def detect_platform(url: str) -> Optional[str]:
    if _YT_RE.search(url): return "YouTube"
    if _SP_RE.search(url): return "Spotify"
    if _SC_RE.search(url): return "SoundCloud"
    return None


def _strip_brackets(s: str) -> str:
    """【】 [] () 브라켓과 내용 제거."""
    s = re.sub(r'[【\[（(][^】\]）)]*[】\]）)]', '', s)
    return s.strip(' -—/')


def _parse_artist_from_title(yt_title: str, channel: str) -> tuple[str, str]:
    """유튜브 제목에서 실제 아티스트와 곡명 추출."""
    # 패턴 1: 【Game | Artist】 또는 [Game | Artist]
    m = re.search(r'[【\[][^】\]]*?\|([^】\]|]+)[】\]]', yt_title)
    if m:
        artist = _strip_brackets(m.group(1).strip())
        clean = _strip_brackets(re.sub(r'\s*[【\[][^】\]]*?[】\]]\s*', '', yt_title))
        return clean or yt_title, artist

    # 패턴 2: "Title / Artist" — 리듬게임 업로드 형식 (【Game】Title / Artist)
    if ' / ' in yt_title:
        parts = yt_title.rsplit(' / ', 1)
        title_part = _strip_brackets(parts[0])
        artist_part = _strip_brackets(parts[1])
        if artist_part:
            return title_part or parts[0].strip(), artist_part

    # 패턴 3: "Artist - Title" (공백 포함 하이픈 기준)
    if ' - ' in yt_title:
        parts = yt_title.split(' - ', 1)
        left, right = parts[0].strip(), parts[1].strip()
        if channel.lower() in left.lower() or len(left) <= len(right):
            return _strip_brackets(right), _strip_brackets(left)
        return _strip_brackets(left), _strip_brackets(right)

    return yt_title, channel


def _audd_valid(recognized: Optional[str]) -> bool:
    """AudD 인식 결과가 신뢰할 수 있는지 검증."""
    if not recognized or len(recognized.strip()) <= 3:
        return False
    # 아랍어·키릴 등 비라틴/비CJK 문자가 40% 초과면 오인식으로 판단
    suspicious = sum(
        1 for c in recognized
        if unicodedata.category(c).startswith('L')
        and not (' ' <= c <= 'ɏ')   # 라틴 계열
        and not ('가' <= c <= '힣')  # 한글
        and not ('぀' <= c <= 'ヿ')  # 히라가나/가타카나
        and not ('一' <= c <= '鿿')  # 한자
    )
    letter_count = sum(1 for c in recognized if unicodedata.category(c).startswith('L'))
    return letter_count == 0 or suspicious / letter_count < 0.4


async def _spotify_token(session: aiohttp.ClientSession) -> Optional[str]:
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        return None
    creds = base64.b64encode(f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode()).decode()
    async with session.post(
        "https://accounts.spotify.com/api/token",
        headers={"Authorization": f"Basic {creds}"},
        data={"grant_type": "client_credentials"},
    ) as r:
        return (await r.json()).get("access_token") if r.status == 200 else None


# ── YouTube 정보 수집 ─────────────────────────────────────────────────────────

async def _youtube_info(session: aiohttp.ClientSession, url: str, db=None) -> Optional[dict]:
    m = _YT_RE.search(url)
    if not m:
        return None
    video_id = m.group(1)

    if not YOUTUBE_API_KEY:
        return {"title": "YouTube 트랙", "artist": "Unknown", "genre": "Unknown",
                "thumbnail": "", "platform": "YouTube", "tags": []}

    async with session.get(
        "https://www.googleapis.com/youtube/v3/videos",
        params={"id": video_id, "key": YOUTUBE_API_KEY, "part": "snippet"},
    ) as r:
        if r.status != 200:
            return None
        items = (await r.json()).get("items", [])
    if not items:
        return None

    s = items[0]["snippet"]
    yt_raw_title = s.get("title", "Unknown")
    channel = s.get("channelTitle", "Unknown")
    thumb = s.get("thumbnails", {}).get("high", {}).get("url", "")
    description = s.get("description", "")

    # 음악 여부 사전 필터링
    category_id = s.get("categoryId", "")
    music_keywords = ["mv", "music", "cover", "remix", "ost", "bgm", "feat",
                      "official", "lyrics", "audio", "live", "ver.", "short"]
    is_music = (category_id == "10" or
                any(k in yt_raw_title.lower() for k in music_keywords))
    if not is_music:
        print(f"[필터] 음악 아님으로 판단 (카테고리={category_id}), 분석 스킵")
        return {"title": yt_raw_title, "artist": channel, "genre": "Unknown",
                "thumbnail": thumb, "platform": "YouTube", "tags": []}

    # Python 파싱 — MusicBrainz/Last.fm 검색용
    py_title, py_artist = _parse_artist_from_title(yt_raw_title, channel)

    # 1단계: AudD 곡 인식 + 오디오 피처 병렬 추출
    (recognized_title, recognized_artist), audio_features = await asyncio.gather(
        _audd_recognize(video_id),
        _extract_audio_features(video_id),
    )

    # AudD 검증
    if _audd_valid(recognized_title) or _audd_valid(recognized_artist):
        search_title = recognized_title or py_title
        search_artist = recognized_artist or py_artist
        print(f"[AudD] 인식 성공 → {search_title!r} / {search_artist!r}")
    else:
        if recognized_title or recognized_artist:
            print(f"[AudD] 오인식 폐기 → {recognized_title!r} / {recognized_artist!r}")
        search_title = py_title
        search_artist = py_artist

    if audio_features:
        raw_b = audio_features.get('raw_bpm', '?')
        print(f"[Librosa] BPM={audio_features['bpm']} (원본={raw_b}), SC={audio_features['spectral_centroid']}, RMS={audio_features['rms']}")
    else:
        print("[Librosa] 오디오 피처 추출 실패")

    # 2단계: MusicBrainz
    genre, tags = await _musicbrainz_genre(session, search_title, search_artist)
    if genre != "Unknown":
        print(f"[MusicBrainz] 장르={genre}, 태그={tags}")

    # 3단계: Last.fm
    if genre == "Unknown":
        genre, tags = await _lastfm_genre(session, search_title, search_artist)
        if genre != "Unknown":
            print(f"[Last.fm] 장르={genre}, 태그={tags}")

    # 4단계: Groq — 원본 제목 통째로 던져서 artist/title/genre/tags 모두 받기
    # DB에서 유사 곡 가져오기 (장르 힌트는 Last.fm/MusicBrainz 결과 활용)
    db_examples = []
    if db and genre != "Unknown":
        bpm_val = audio_features.get("bpm") if audio_features else None
        db_examples = db.find_similar(genre, bpm_val, limit=3)

    groq_result = await _groq_analyze(yt_raw_title, channel, description, audio_features, db_examples)
    print(f"[Groq] {groq_result}")
    if groq_result.get("genre"):
        genre = groq_result["genre"]
        tags = groq_result.get("tags", [])
    if groq_result.get("artist"):
        py_artist = groq_result["artist"]

    # 최후: YouTube 카테고리
    if not genre or genre == "Unknown":
        genre = _YT_CATEGORIES.get(s.get("categoryId", ""), "Music")
        tags = s.get("tags", [])[:3]
        print(f"[YT Fallback] 장르={genre}")

    # 보컬로이드 키워드 감지
    search_text = f"{yt_raw_title} {channel} {description[:200]}"
    tags = _apply_vocaloid_tag(search_text, tags)

    return {"title": yt_raw_title, "artist": py_artist, "genre": genre,
            "thumbnail": thumb, "platform": "YouTube", "tags": tags,
            "bpm": audio_features.get("bpm") if audio_features else None}


# ── Spotify 정보 수집 ─────────────────────────────────────────────────────────

async def _spotify_info(session: aiohttp.ClientSession, url: str) -> Optional[dict]:
    m = _SP_RE.search(url)
    if not m:
        return None
    token = await _spotify_token(session)
    if not token:
        return {"title": "Spotify 트랙", "artist": "Unknown", "genre": "Unknown",
                "thumbnail": "", "platform": "Spotify", "tags": []}

    headers = {"Authorization": f"Bearer {token}"}
    async with session.get(f"https://api.spotify.com/v1/tracks/{m.group(1)}", headers=headers) as r:
        if r.status != 200:
            return None
        track = await r.json()

    title = track.get("name", "Unknown")
    artists = [a["name"] for a in track.get("artists", [])]
    artist_ids = [a["id"] for a in track.get("artists", [])]
    images = track.get("album", {}).get("images", [])
    thumbnail = images[0]["url"] if images else ""

    genre, tags = "Unknown", []
    if artist_ids:
        async with session.get(f"https://api.spotify.com/v1/artists/{artist_ids[0]}", headers=headers) as r:
            if r.status == 200:
                genres = (await r.json()).get("genres", [])
                genre = genres[0] if genres else "Unknown"
                tags = genres[:3]

    if genre == "Unknown":
        genre, tags = await _lastfm_genre(session, title, ", ".join(artists))
    if genre == "Unknown":
        groq_result = await _groq_analyze(f"{', '.join(artists)} - {title}", "", "")
        if groq_result.get("genre"):
            genre = groq_result["genre"]
            tags = groq_result.get("tags", [])

    return {"title": title, "artist": ", ".join(artists), "genre": genre,
            "thumbnail": thumbnail, "platform": "Spotify", "tags": tags}


# ── 메인 진입점 ───────────────────────────────────────────────────────────────

async def get_music_info(url: str, db=None) -> Optional[dict]:
    platform = detect_platform(url)
    if not platform:
        return None
    async with aiohttp.ClientSession() as session:
        if platform == "YouTube":
            return await _youtube_info(session, url, db=db)
        if platform == "Spotify":
            return await _spotify_info(session, url)
        if platform == "SoundCloud":
            return {"title": "SoundCloud 트랙", "artist": "Unknown", "genre": "Unknown",
                    "thumbnail": "", "platform": "SoundCloud", "tags": []}
    return None
