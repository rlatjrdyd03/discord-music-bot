# 🎵 Discord Music Bot

디스코드 채널에 올라오는 YouTube / Spotify / SoundCloud 링크를 자동으로 감지하고, AI 기반 장르 분석 후 데이터베이스에 저장하는 봇입니다.

## 주요 기능

- 지정 채널에서 음악 링크 자동 감지 및 저장
- Librosa 오디오 분석 (BPM, 주파수 특성 추출)
- Groq AI (llama-3.3-70b) 기반 세부 장르 자동 분류
- AudD 오디오 핑거프린팅으로 곡 인식
- MusicBrainz / Last.fm 메타데이터 조회
- 동적 Few-shot: 과거 저장 곡을 참고해 분류 정확도 향상
- Vocaloid / UTAU 캐릭터 자동 감지 태그

## 슬래시 커맨드

| 커맨드 | 설명 |
|---|---|
| `/list` | 저장된 음악 목록 (페이지 지원, 플랫폼 필터) |
| `/search` | 제목 / 아티스트 / 장르 / 태그로 검색 |
| `/random` | 랜덤 음악 추천 |
| `/top` | 최근 추가된 음악 TOP 5 |
| `/stats` | 플랫폼별 / 장르별 / 유저별 통계 |
| `/delete` | 내가 추가한 음악 삭제 |
| `/clear` | 내 음악 전체 삭제 / 전체 초기화 (관리자) |

## 설치 방법

### 1. 패키지 설치

```bash
pip install -r requirements.txt
pip install librosa soundfile yt-dlp
```

ffmpeg도 필요합니다:
```bash
winget install ffmpeg
```

### 2. 환경 변수 설정

`.env.example`을 복사해 `.env`로 이름을 바꾸고 각 항목을 채워주세요.

```bash
cp .env.example .env
```

| 변수 | 설명 | 필수 |
|---|---|---|
| `DISCORD_TOKEN` | 디스코드 봇 토큰 | ✅ |
| `MUSIC_CHANNEL_ID` | 링크를 감지할 채널 ID | ✅ |
| `YOUTUBE_API_KEY` | YouTube Data API v3 키 | ✅ |
| `GROQ_API_KEY` | Groq API 키 (llama-3.3-70b) | ✅ |
| `LASTFM_API_KEY` | Last.fm API 키 | 선택 |
| `AUDD_API_KEY` | AudD 오디오 인식 API 키 | 선택 |

### 3. 실행

```bash
python bot.py
```

## 분석 파이프라인

```
링크 감지
  ├── AudD 오디오 핑거프린팅 (곡 인식)    ─┐ 병렬
  └── Librosa BPM / 주파수 분석          ─┘
         │
    MusicBrainz DB 조회
         │ 실패 시
    Last.fm 커뮤니티 태그
         │
    Groq AI 장르 분류
    (DB 유사 곡 동적 Few-shot 포함)
         │
    Discord 임베드 출력 + DB 저장
```

## 기술 스택

- `discord.py` 2.x (슬래시 커맨드)
- `librosa` (오디오 분석)
- `yt-dlp` (오디오 스트림 추출)
- `aiohttp` (비동기 HTTP)
- `SQLite` (로컬 DB)
- Groq API / AudD API / YouTube Data API / Last.fm API / MusicBrainz API
