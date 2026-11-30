"""카카오톡 알림 처음 설정 (PC에서 한 번만 실행).

실행: python -X utf8 kakao_setup.py
순서: REST API 키 입력 → 브라우저에서 카카오 로그인·동의 → 주소창 주소 붙여넣기
     → 시험 메시지 발송 → GitHub Secret에 넣을 리프레시 토큰이 화면에 나옴
"""

from getpass import getpass
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

import kakao

REDIRECT = "https://localhost"


def main():
    print("카카오 개발자 사이트 > 내 애플리케이션 > 앱 키 의 'REST API 키'를 붙여넣으세요.")
    rest_key = getpass("REST API 키 (화면에 안 보임): ").strip()
    secret = getpass("Client Secret (사용 안 하면 Enter): ").strip()
    url = "https://kauth.kakao.com/oauth/authorize?" + urlencode({
        "client_id": rest_key, "redirect_uri": REDIRECT, "response_type": "code", "scope": "talk_message",
    })
    print("\n브라우저가 열리면 카카오 로그인 후 '동의하고 계속하기'를 누르세요.")
    print("그 뒤 '사이트에 연결할 수 없음' 화면이 나오는 것이 정상입니다.")
    print("그때 주소창의 주소 전체(https://localhost/?code=... )를 복사해 붙여넣으세요.\n")
    if not webbrowser.open(url):
        print(url)
    pasted = input("주소 붙여넣기: ").strip()
    code = parse_qs(urlsplit(pasted).query).get("code", [pasted])[0]
    try:
        result = kakao.token_request(
            rest_key, secret, grant_type="authorization_code", redirect_uri=REDIRECT, code=code,
        )
        if "refresh_token" not in result:
            raise kakao.KakaoError("토큰을 받지 못했습니다. 주소를 다시 확인하세요.")
        kakao.send_text(result["access_token"], "나라장터 공고 알림 연결이 완료되었습니다.", "https://www.g2b.go.kr")
    except kakao.KakaoError as error:
        print(f"\n실패: {error}")
        print("Redirect URI(https://localhost) 등록, 카카오 로그인 켜기, 메시지 동의항목을 확인하세요.")
        return 1
    print("\n카카오톡 '나와의 채팅'에 시험 메시지를 보냈습니다.")
    print("아래 값을 GitHub Secret 'KAKAO_REFRESH_TOKEN'에 붙여넣으세요 (남에게 보여 주지 마세요):\n")
    print(result["refresh_token"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
