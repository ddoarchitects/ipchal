"""카카오톡 알림 처음 설정 (PC에서 한 번만 실행).

실행: python -X utf8 kakao_setup.py
순서: REST API 키, 클라이언트 시크릿 입력 → 브라우저에서 카카오 로그인·동의
     → 주소창 주소 붙여넣기 → 시험 메시지 발송 → GitHub Secret에 넣을 리프레시 토큰 표시
"""

from getpass import getpass
import re
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

import kakao

REDIRECT = "https://localhost"


def ask_rest_key():
    while True:
        raw = input("REST API 키를 붙여넣고 Enter: ")
        # 붙여넣기 때 섞이는 특수문자·중복을 걸러 낸다.
        found = re.findall(r"[0-9a-f]{32}", raw.lower())
        if found and len(set(found)) == 1:
            print(f"  → 확인: {found[0][:6]}…{found[0][-4:]}")
            return found[0]
        print("  REST API 키는 영문 소문자·숫자 32자리입니다. 한 번만 붙여넣어 다시 시도하세요.")


def ask_secret():
    while True:
        raw = getpass("클라이언트 시크릿(카카오 로그인) 코드를 붙여넣고 Enter (화면에 안 보임, 없으면 그냥 Enter): ")
        found = re.findall(r"[A-Za-z0-9]{20,}", raw)
        if not raw.strip():
            return ""
        if found and len(set(found)) == 1:
            print(f"  → 확인: {len(found[0])}자리 입력됨")
            return found[0]
        print("  코드를 알아보지 못했습니다. 복사 아이콘으로 한 번만 복사해 다시 붙여넣으세요.")


def ask_code():
    while True:
        pasted = input("\n로그인 후 주소창 주소(https://localhost/?code=...)를 붙여넣고 Enter: ").strip()
        query = parse_qs(urlsplit(pasted).query)
        if "code" in query and "localhost" in pasted:
            return query["code"][0]
        if "kauth.kakao.com" in pasted:
            print("  이것은 로그인 '전' 주소입니다. 브라우저에서 로그인과 '동의하고 계속하기'를 마친 뒤,")
            print("  '사이트에 연결할 수 없음' 화면의 주소를 복사하세요.")
        elif "error" in query:
            print(f"  카카오가 거절했습니다: {query.get('error_description', query['error'])[0]}")
        else:
            print("  주소에 code= 가 없습니다. 주소창 주소 전체를 다시 복사하세요.")


def main():
    print("카카오 디벨로퍼스 > 앱 > 플랫폼 키 > REST API 키 화면에서 값을 복사합니다.\n")
    rest_key = ask_rest_key()
    secret = ask_secret()
    url = "https://kauth.kakao.com/oauth/authorize?" + urlencode({
        "client_id": rest_key, "redirect_uri": REDIRECT, "response_type": "code", "scope": "talk_message",
    })
    print("\n브라우저가 열리면 카카오 로그인 후, 동의 화면에서 '카카오톡 메시지 전송'에")
    print("반드시 체크하고 '동의하고 계속하기'를 누르세요.")
    print("그 뒤 '사이트에 연결할 수 없음' 화면이 나오는 것이 정상입니다.")
    print("브라우저가 안 열리면 아래 주소를 브라우저에 직접 붙여넣으세요:\n" + url)
    webbrowser.open(url)
    code = ask_code()
    try:
        result = kakao.token_request(
            rest_key, secret, grant_type="authorization_code", redirect_uri=REDIRECT, code=code,
        )
        if "refresh_token" not in result:
            raise kakao.KakaoError("토큰을 받지 못했습니다.")
        kakao.send_text(result["access_token"], "나라장터 공고 알림 연결이 완료되었습니다.", "https://ddoarchitects.github.io/ipchal/")
    except kakao.KakaoError as error:
        print(f"\n실패: {error}")
        if "-402" in str(error):
            print("동의 화면에서 '카카오톡 메시지 전송'에 체크하지 않았습니다. 다시 실행해 체크하고 동의하세요.")
            return 1
        print("KOE101: REST API 키 오류 / KOE010: 클라이언트 시크릿 오류 / KOE320: 주소(code)가 만료됨 → 다시 실행하세요.")
        return 1
    print("\n카카오톡 '나와의 채팅'에 시험 메시지를 보냈습니다.")
    print("아래 값을 GitHub Secret 'KAKAO_REFRESH_TOKEN'에 붙여넣으세요 (남에게 보여 주지 마세요):\n")
    print(result["refresh_token"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
