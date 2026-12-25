import os
import re
import time
from typing import TypeVar

from pydantic import BaseModel

DEFAULT_VIEWPORT = {"width": 1440, "height": 1400}
DEFAULT_DEVICE_SCALE_FACTOR = 2.5
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
MAX_AUTO_DETECT_PAGES = 4

PREFERRED_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.7-flash",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
]

_EXCLUDED_MODEL_KEYWORDS = (
    "embedding",
    "imagen",
    "veo",
    "tts",
    "audio",
    "aqa",
    "learnlm",
    "robotics",
    "computer-use",
)

_AUTH_ERROR_TOKENS = (
    "401",
    "403",
    "API_KEY_INVALID",
    "INVALID_ARGUMENT: API key",
    "PERMISSION_DENIED",
    "UNAUTHENTICATED",
)

_TRANSIENT_ERROR_TOKENS = (
    "429",
    "500",
    "503",
    "504",
    "UNAVAILABLE",
    "DEADLINE_EXCEEDED",
    "RESOURCE_EXHAUSTED",
    "TIMED OUT",
    "TIMEOUT",
)

TModel = TypeVar("TModel", bound=BaseModel)


def get_config_path() -> str:
    """設定ファイル（stores.json）のパスを環境変数またはデフォルトから取得します。"""
    return os.environ.get("STORES_CONFIG_PATH", "stores.json")


def next_store_id(stores: list[dict]) -> str:
    """既存店舗と衝突しない新しい store_id を採番します。"""
    max_num = 0
    for store in stores:
        match = re.match(r"^store_(\d+)$", str(store.get("id", "")))
        if match:
            max_num = max(max_num, int(match.group(1)))
    return f"store_{max_num + 1}"


def is_auth_error(err_msg: str) -> bool:
    upper = err_msg.upper()
    return any(token.upper() in upper for token in _AUTH_ERROR_TOKENS)


def is_transient_error(err_msg: str) -> bool:
    upper = err_msg.upper()
    return any(token.upper() in upper for token in _TRANSIENT_ERROR_TOKENS)


def get_target_models(client) -> list[str]:
    """
    利用可能な Gemini モデル一覧から優先順にモデルを選択します。
    優先リストに該当がない場合は、利用可能な gemini 系生成モデル（flash優先）へ自動フォールバックします。
    """
    try:
        raw_models = list(client.models.list())
        available_names: list[str] = []
        generative_names: list[str] = []

        for m in raw_models:
            name = getattr(m, "name", "")
            short_name = name.replace("models/", "")
            if not short_name:
                continue
            available_names.append(short_name)

            actions = (
                getattr(m, "supported_actions", None)
                or getattr(m, "supported_generation_methods", None)
                or []
            )
            supports_generate = (not actions) or any("generateContent" in str(a) for a in actions)
            lower_name = short_name.lower()
            if (
                supports_generate
                and lower_name.startswith("gemini-")
                and not any(k in lower_name for k in _EXCLUDED_MODEL_KEYWORDS)
            ):
                generative_names.append(short_name)

        selected = [p for p in PREFERRED_MODELS if p in available_names]
        if selected:
            return selected

        if generative_names:
            def _model_sort_key(model_name: str):
                nums = [int(x) for x in re.findall(r"\d+", model_name)]
                # flash系を優先し、数値バージョンが大きい（新しい）モデルを前に並べる
                return (0 if "flash" in model_name.lower() else 1, [-n for n in nums], model_name)

            generative_names.sort(key=_model_sort_key)
            return generative_names[:5]

        return list(PREFERRED_MODELS)
    except Exception:
        return list(PREFERRED_MODELS)


def call_gemini_with_fallback(
    client,
    models: list[str],
    contents: list,
    response_schema: type[TModel],
    label: str = "",
    retry_delay: float = 3.0,
) -> TModel:
    """
    構造化出力付きで Gemini API を呼び出し、一時エラー時のリトライと
    次モデルへのフォールバックを統一的に処理します。
    認証エラーは即時送出します。
    """
    from google.genai import types

    last_error: Exception | None = None
    prefix = f"[{label}] " if label else ""

    for model_name in models:
        for attempt in range(2):
            try:
                print(f"  {prefix}AI推論中 ({model_name})...", flush=True)
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=response_schema,
                        temperature=0.0,
                    ),
                )
                text = getattr(response, "text", None)
                if not text:
                    raise ValueError("Gemini API から空のレスポンスが返されました")
                return response_schema.model_validate_json(text)
            except Exception as e:
                last_error = e
                err_msg = str(e)
                if is_auth_error(err_msg):
                    raise
                print(f"  {prefix}[APIエラー] ({model_name}): {err_msg[:180]}", flush=True)
                if is_transient_error(err_msg) and attempt == 0:
                    print(f"  {prefix}一時エラーのため {retry_delay:.0f}秒後に再試行します...", flush=True)
                    time.sleep(retry_delay)
                    continue
                break

    raise RuntimeError(f"すべてのモデルで推論に失敗しました: {last_error}")


def goto_with_fallback(
    page,
    url: str,
    timeout: int = 45000,
    networkidle_timeout: int = 25000,
    settle_ms: int = 3500,
) -> None:
    """
    広告タグ等で networkidle にならないページでも落ちにくいように、
    networkidle → domcontentloaded へフォールバックしてページを開きます。
    """
    try:
        page.goto(url, wait_until="networkidle", timeout=networkidle_timeout)
    except Exception as e:
        print(f"  [読み込みフォールバック] networkidle 待機タイムアウトのため通常読込へ切替: {str(e)[:120]}", flush=True)
        current_url = getattr(page, "url", "")
        if not current_url or current_url == "about:blank":
            page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        else:
            try:
                page.wait_for_load_state("load", timeout=10000)
            except Exception:
                pass

    page.wait_for_timeout(settle_ms)
    try:
        page.evaluate("window.scrollTo(0, 0)")
    except Exception:
        pass
    page.wait_for_timeout(1000)


def click_and_follow_popup(
    context,
    page,
    x: int | None = None,
    y: int | None = None,
    selector: str | None = None,
    wait_ms: int = 4000,
):
    """
    指定セレクタまたは座標をクリックし、新しいタブ（target="_blank" 等）が開いた場合は
    新しいページへ切り替えて返します。
    """
    before_pages = list(getattr(context, "pages", [page]))
    viewport = getattr(page, "viewport_size", None)

    clicked = False
    if selector:
        try:
            page.locator(selector).first.click(timeout=10000)
            clicked = True
        except Exception as e:
            print(f"  [セレクタクリック失敗] {selector}: {str(e)[:120]}", flush=True)

    if not clicked:
        if x is None or y is None:
            raise ValueError("クリック対象のセレクタまたは座標が指定されていません")
        page.mouse.click(x, y)

    page.wait_for_timeout(wait_ms)

    after_pages = list(getattr(context, "pages", [page]))
    new_pages = [p for p in after_pages if p not in before_pages]
    active_page = new_pages[-1] if new_pages else page

    if active_page is not page:
        print("  [新規タブ検出] 開いたチラシタブへ切り替えました", flush=True)
        if viewport:
            try:
                active_page.set_viewport_size(viewport)
            except Exception:
                pass
        try:
            active_page.wait_for_load_state("load", timeout=15000)
        except Exception:
            pass
        active_page.wait_for_timeout(1500)

    try:
        active_page.evaluate("window.scrollTo(0, 0)")
    except Exception:
        pass
    active_page.wait_for_timeout(1000)
    return active_page
