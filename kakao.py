"""카카오톡 '나에게 보내기'로 알림을 보낸다.

필요한 환경변수 (GitHub Secrets에 저장):
  KAKAO_REST_KEY       카카오 앱의 REST API 키
  KAKAO_REFRESH_TOKEN  kakao_setup.py로 한 번 받아 둔 리프레시 토큰
  KAKAO_CLIENT_SECRET  (앱에서 Client Secret을 켠 경우만)
"""

import json
import os
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TOKEN_URL = "https://kauth.kakao.com/oauth/token"
SEND_URL = "https://kapi.kakao.com/v2/api/talk/memo/default/send"
TEXT_LIMIT = 200  # 카카오 텍스트 템플릿 글자 수 한도
# GitHub 서버에서 카카오 접속이 가끔 실패해(2026-12-14·15) 간격을 늘려 가며 다시 시도한다.
RETRY_WAITS = (5, 15, 30)


class KakaoError(Exception):
    """토큰 값이 들어가지 않은 오류 메시지."""


def _post(url, data, token=None, waits=RETRY_WAITS):
    for attempt in range(len(waits) + 1):
        try:
            return _post_once(url, data, token)
        except KakaoError as failure:
            if not getattr(failure, "retry", False) or attempt == len(waits):
                raise
            print(f"카카오 접속 재시도 {attempt + 1}/{len(waits)} ({waits[attempt]}초 후): {failure}", flush=True)
            sleep(waits[attempt])


def _post_once(url, data, token=None):
    headers = {"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=urlencode(data).encode("utf-8"), headers=headers, method="POST")
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        try:
            detail = json.loads(error.read().decode("utf-8"))
            code = detail.get("error_code") or detail.get("code") or detail.get("error") or ""
        except ValueError:
            code = ""
        raise KakaoError(f"카카오 API 오류 (HTTP {error.code} {code})".strip()) from None
    except (URLError, TimeoutError, OSError) as error:
        # 원인 이름만 붙인다 (주소·토큰은 넣지 않는다).
        reason = getattr(error, "reason", error)
        failure = KakaoError(f"카카오 서버에 접속하지 못했습니다. ({type(reason).__name__})")
        failure.retry = True
        raise failure from None


def token_request(rest_key, secret="", **fields):
    data = {"client_id": rest_key, **fields}
    if secret:
        data["client_secret"] = secret
    return _post(TOKEN_URL, data)


def access_token():
    """리프레시 토큰으로 접근 토큰을 받는다. 리프레시 토큰이 새로 나오면 파일에 적어 둔다."""
    rest_key = os.environ.get("KAKAO_REST_KEY", "").strip()
    refresh = os.environ.get("KAKAO_REFRESH_TOKEN", "").strip()
    if not rest_key or not refresh:
        raise KakaoError("KAKAO_REST_KEY 또는 KAKAO_REFRESH_TOKEN이 설정되지 않았습니다.")
    result = token_request(
        rest_key, os.environ.get("KAKAO_CLIENT_SECRET", "").strip(),
        grant_type="refresh_token", refresh_token=refresh,
    )
    new_refresh = result.get("refresh_token")
    target = os.environ.get("KAKAO_NEW_TOKEN_FILE", "").strip()
    if new_refresh and target:
        Path(target).write_text(new_refresh, encoding="utf-8")
    if "access_token" not in result:
        raise KakaoError("카카오 접근 토큰을 받지 못했습니다.")
    return result["access_token"]


def clip(text, limit=TEXT_LIMIT):
    return text if len(text) <= limit else text[: limit - 1] + "…"


def send_text(token, text, link_url, button="목록 보기"):
    template = {
        "object_type": "text",
        "text": clip(text),
        "link": {"web_url": link_url, "mobile_web_url": link_url},
        "button_title": button,
    }
    result = _post(SEND_URL, {"template_object": json.dumps(template, ensure_ascii=False)}, token)
    if result.get("result_code") != 0:
        raise KakaoError("카카오톡 메시지를 보내지 못했습니다.")


def send(text, link_url):
    send_text(access_token(), text, link_url)
