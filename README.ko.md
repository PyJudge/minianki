# miniAnki

[English](README.md) | **한국어** | [日本語](README.ja.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md)

**작은 전자책 리더기를 Anki 전용 기기로.**

miniAnki는 Xteink 리더기(X3, X4, X4 Classic, X4 Pro)에서 Anki 덱을 공부하게 해 줍니다. 컴퓨터의 Anki와 한 번
동기화해 두면 인터넷 없이 원하는 만큼 공부할 수 있습니다. 다시 동기화하면 리더기에서 공부한 기록이 Anki에서 공부한 것과
똑같이 반영됩니다.

<p align="center"><img src="docs/media/study.gif" alt="X4 Pro에서 공부하는 모습" width="260"></p>

## 특징

- **쓰던 덱을 그대로.** Anki에서 덱을 고르면 카드와 그림, 복습 일정까지 그대로 옮겨집니다.
- **인터넷 없이 공부.** 동기화할 때만 Wi-Fi나 USB 케이블이 필요합니다.
- **Anki와 같은 스케줄러.** Anki 26.09.5의 스케줄러(FSRS 6.6.2 포함)를 리더기에 그대로 옮겼습니다.
  복습 간격은 Anki 엔진과 대조해 검증했고, 하루 한도와 카드 순서도 Anki 규칙을 따릅니다.
- **안전한 동기화.** Anki 동기화와 같은 규칙으로 기록을 합치고, 합치기 전에 컬렉션을 백업합니다.
  이후 AnkiWeb 동기화에도 영향이 없습니다.
- **바뀐 것만 보냅니다.** 첫 동기화 뒤에는 바뀐 덱만 리더기로 다시 보냅니다. 부가 기능이 리더기 덱의 백업을
  남기며, `Tools > miniAnki: Restore the reader from a backup...`로 되돌릴 수 있습니다.

<p align="center"><img src="docs/media/sync.gif" alt="Anki와 동기화하는 모습" width="640"></p>

## 설치

1. **펌웨어**: [최신 릴리스](../../releases/latest)에서 리더기에 맞는 파일을 내려받습니다.

   | 리더기 | 파일 |
   |---|---|
   | X4 Pro | `miniAnki-<version>-crosspoint<base>-x4pro.bin` |
   | X4 Classic (X4C) | `miniAnki-<version>-crosspoint<base>-x4c.bin` |
   | X4 | `miniAnki-<version>-crosspoint<base>-x4.bin` |
   | X3 | `miniAnki-<version>-crosspoint<base>-x3.bin` |

   `<base>`는 miniAnki의 바탕이 된 CrossPoint Reader 버전입니다. 크롬이나 엣지에서
   https://crosspointreader.com/#flash-tools 에 들어가 리더기를 고르고, `Custom .bin`에서 내려받은 파일을 선택합니다.
   SD 카드에 있는 책은 지워지지 않습니다.
2. **Anki 부가 기능**: `minianki-<version>.ankiaddon`을 더블클릭하거나 `Tools > Add-ons > Install from file...`에서
   설치한 뒤 Anki를 다시 시작합니다.
3. **시계 맞추기**: 리더기의 `Settings > System > Clock`에서 시간대를 고르고 `Sync Clock Now`를 한 번 누릅니다.

펌웨어와 부가 기능은 같은 릴리스의 것을 씁니다(동기화할 때 부가 기능이 확인합니다).

## 사용법

1. 리더기에서 `miniAnki` > `Menu` > `Connect to computer`를 누릅니다(Wi-Fi 또는 USB 드라이브).
2. Anki에서 `Tools > miniAnki: Sync with the reader...`를 엽니다. `Device`에서 리더기 기종을 고르고 Wi-Fi나
   SD 카드 폴더를 선택합니다. 리더기로 보낼 덱에 체크하고 `Sync`를 누릅니다.
3. 리더기에서 공부합니다. 동기화는 언제든 다시 하면 됩니다.

### 리더기에서 공부하기

카드 화면 아래에는 `Menu · Undo · Again · Good` 버튼이 있고, Again과 Good 위에는 다음 복습까지의 간격이 표시됩니다.

| 동작 | X4 Pro (터치) | X3, X4, X4 Classic (버튼) |
|---|---|---|
| 답 보기 | 양옆 버튼 중 하나, 또는 카드를 누름 | `Again`이나 `Good` 버튼 |
| Again | 왼쪽 옆 버튼, 또는 `Again`을 누름 | 아래 세 번째 버튼 |
| Good | 오른쪽 옆 버튼, 또는 `Good`을 누름 | 아래 네 번째 버튼 |
| 되돌리기 | `Undo`를 누름 | 아래 두 번째 버튼 |
| 메뉴(플래그, 노트 삭제, 덱 나가기) | `Menu`를 누름 | 아래 첫 번째 버튼 |
| 긴 카드 스크롤 | 위아래로 스와이프 | 위·아래 옆 버튼 |

더 공부할 카드가 없으면 `Again`과 `Good` 자리가 모두 `Exit`으로 바뀌고, 누르면 덱 목록으로 돌아갑니다.
`Menu`는 메뉴(되돌릴 것이 있으면 되돌리기, 덱 나가기)를 엽니다.

<p align="center"><img src="docs/media/buttons.gif" alt="X4 Classic에서 버튼으로 공부하는 모습" width="260"></p>

버튼형 리더기의 덱 목록에서는 옆 버튼으로 덱을 고르고 `Confirm`으로 엽니다. `Left`를 누르면 메뉴(컴퓨터 연결,
카드 글꼴과 크기, 순서 섞기, 덱 삭제)가 열리고, `Back`을 누르면 홈으로 돌아갑니다.

### New and missed

덱 목록의 `New and missed`에서는 오늘 공부한 카드를 다시 연습할 수 있습니다. 오늘 Again을 누른 카드와 오늘 처음
공부한 새 카드가 나오며, 동기화 전에 Anki에서 공부한 카드도 포함됩니다. 연습은 복습 일정에 영향을 주지 않습니다.
Again을 누른 카드는 다시 나오고 Good을 누른 카드는 빠지며, Undo로 둘 다 되돌릴 수 있습니다. 도중에 나가도
다음에 남은 카드부터 이어서 합니다. `Menu > Shuffle new & missed`를 켜면 라운드마다 순서를 섞어서 보여 줍니다.

## 제한 사항

- **소리와 동영상은 재생되지 않습니다.**
- 수식(MathJax)은 유니코드 문자로 비슷하게 표시됩니다. 아랍 문자, 데바나가리(힌디어)·태국·크메르 문자처럼 조합이 복잡한
  문자는 표시되지 않습니다.
- 필터 덱은 지원하지 않습니다. 덱 옵션은 리더기가 아니라 Anki에서 바꿉니다.
- 리더기에서는 Anki의 부하 분산(load balancer)을 쓰지 않으므로, 복습일이 퍼지(fuzz) 범위 안에서 하루이틀 다를 수 있습니다.
- 리더기의 `Settings > OTA update`는 쓰지 마세요. miniAnki가 원래 CrossPoint Reader로 바뀝니다.

## 빌드

[docs/BUILD.md](docs/BUILD.md)(영어)를 참고하세요.

## 출처와 라이선스

- 펌웨어(`firmware/`)는 [CrossPoint Reader](https://github.com/crosspoint-reader/crosspoint-reader)를 포크한 것이며
  [FreeInk SDK](https://github.com/Free-Ink/freeink-sdk)를 씁니다(둘 다 MIT).
- 스케줄러는 [Anki](https://github.com/ankitects/anki)(AGPL-3.0-or-later)의 코드를 옮긴 것입니다.
- miniAnki는 Anki, Xteink와 관련이 없는 독립 프로젝트입니다.

---

miniAnki가 공부에 도움이 되었다면 GitHub에서 ⭐를 눌러 주세요. 다른 분들이 이 프로젝트를 찾는 데 도움이 됩니다.
