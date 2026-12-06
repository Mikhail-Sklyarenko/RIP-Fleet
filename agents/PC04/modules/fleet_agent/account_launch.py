"""Launch one saved Steam account from the local vault. No password crosses this module's result."""
from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from pathlib import Path

FRESH_SEC = 3.0

_MATCH = "match"
_OTHER = "other"


@dataclass(frozen=True)
class SteamView:
    steam: bool | None
    cs2: bool | None
    identity: str = ""
    steam_id64: str = ""
    account_name: str = ""
    age: float | None = None
    session_interactive: bool | None = None
    vault_code: str = ""
    vault_has_login: bool = False
    catalog_found: bool = False
    catalog_steam_id64: str = ""
    remembered_known: bool = False
    remembered_login: str = ""
    auto_login: str | None = None
    password_saved: bool = False
    auth_window: str = ""


@dataclass(frozen=True)
class Decision:
    action: str
    status: str
    message: str


def _steam64(value: str) -> bool:
    return len(value) == 17 and value.isdigit() and value.startswith("7656")


def _fresh(view: SteamView) -> bool:
    return (
        view.identity in {"steam_local", "gsi"}
        and view.age is not None
        and 0 <= view.age <= FRESH_SEC
    )


def _same_account(login: str, view: SteamView) -> str:
    """Match only an observed account name. A SteamID64 cannot replace that name."""
    name = view.account_name.strip()
    catalog = view.catalog_steam_id64 if _steam64(view.catalog_steam_id64) else ""
    measured = view.steam_id64 if _steam64(view.steam_id64) else ""
    ids_conflict = bool(catalog and measured and catalog != measured)
    name_match = bool(name) and name.lower() == login.lower()
    if name_match and ids_conflict:
        return ""
    if name_match:
        return _MATCH
    if name and name.lower() != login.lower():
        return _OTHER
    return ""


def classify_auth_window(login: str, *, login_open, main_visible) -> str:
    """Use the existing Steam window split. Unknown is not a completed login."""
    try:
        if login_open():
            return "login"
        if main_visible(login) is not None:
            return "main"
    except Exception:
        return "unknown"
    return "unknown"


def confirm_account(login: str, view: SteamView) -> str:
    """What a fresh observation proves. A missing or old reading proves nothing.

    ``steam_local`` is the ActiveUser registry value. It counts only together with
    the existing observation that the logged-in Steam window is visible.
    """
    if not _fresh(view) or view.identity == "mismatch":
        return ""
    if view.identity == "steam_local" and view.auth_window != "main":
        return ""
    return _same_account(login, view)


def _remembered(users: dict) -> tuple[bool, str, bool]:
    """(file understood, MostRecent account, Steam saved that password for auto-login)."""
    chosen = []
    for info in users.values():
        if not isinstance(info, dict) or str(info.get("MostRecent") or "") != "1":
            continue
        saved = str(info.get("RememberPassword") or "") == "1" and str(info.get("AllowAutoLogin") or "1") != "0"
        chosen.append((str(info.get("AccountName") or ""), saved))
    if len(chosen) > 1:
        return False, "", False
    if len(chosen) == 1:
        return True, chosen[0][0], chosen[0][1]
    return True, "", False


def read_remembered_login() -> tuple[bool, str, bool]:
    """Who Steam would sign in by itself. An unreadable file is not an empty answer."""
    from modules.fleet_agent.identity import IdentityProbe, parse_vdf
    _active, steam_path = IdentityProbe()._registry()
    if not steam_path:
        return False, "", False
    path = Path(steam_path) / "config" / "loginusers.vdf"
    if not path.is_file():
        return False, "", False
    try:
        users = parse_vdf(path.read_text(encoding="utf-8", errors="replace")).get("users", {})
    except OSError:
        return False, "", False
    return _remembered(users if isinstance(users, dict) else {})


def read_auto_login_user() -> str | None:
    """Registry AutoLoginUser. None means the value could not be read."""
    if sys.platform != "win32":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            return str(winreg.QueryValueEx(key, "AutoLoginUser")[0])
    except FileNotFoundError:
        return ""
    except OSError:
        return None


def interactive_session() -> bool | None:
    """True only for the active console session with an open desktop. Never switches sessions."""
    if sys.platform != "win32":
        return None
    import ctypes
    try:
        kernel = ctypes.windll.kernel32
        user = ctypes.windll.user32
        session = ctypes.c_uint()
        if not kernel.ProcessIdToSessionId(kernel.GetCurrentProcessId(), ctypes.byref(session)):
            return None
        active = int(kernel.WTSGetActiveConsoleSessionId())
        if active == 0xFFFFFFFF or int(session.value) != active:
            return False
        desktop = user.OpenInputDesktop(0, False, 0x0001)
        if not desktop:
            return False
        user.CloseDesktop(desktop)
        return True
    except Exception:
        return None


def decide(login: str, view: SteamView) -> Decision:
    """Choose the only safe next step. Unknown never becomes permission to start Steam."""
    login = login.strip()
    if not view.catalog_found:
        return Decision("missing", "error", "Аккаунт не найден на этом компьютере.")
    if view.vault_code in {"bad_key", "corrupt", "unreadable", "missing"}:
        return Decision("vault", "error", "Защищённое хранилище недоступно.")
    if not view.vault_has_login:
        return Decision("vault", "error", "Аккаунт не найден в хранилище этого компьютера.")
    if view.steam is None or view.cs2 is None:
        return Decision("unknown", "error", "Состояние Steam неизвестно. Запуск отменён.")
    if view.steam:
        found = confirm_account(login, view)
        if found == _MATCH:
            return Decision("use", "steam", "")
        if found == _OTHER:
            return Decision("other", "other", "На компьютере уже запущен другой аккаунт")
        # A visible login window is the absence of a completed session. The
        # existing GUI sign-in types the assigned account. An unknown window,
        # a running game, or a locked desktop is not that evidence.
        if view.auth_window == "login" and view.cs2 is False:
            if view.session_interactive is False:
                return Decision("session", "error", "Сеанс Windows недоступен.")
            if view.session_interactive is True:
                return Decision("sign_in", "steam", "")
        return Decision("unknown", "error", "Состояние Steam неизвестно. Запуск отменён.")
    if view.cs2:
        return Decision("cs2", "error", "CS2 запущена. Запуск аккаунта отменён.")
    if view.session_interactive is not True:
        return Decision("session", "error", "Сеанс Windows недоступен.")
    if not view.remembered_known or view.auto_login is None:
        return Decision("unknown", "error", "Состояние Steam неизвестно. Запуск отменён.")
    auto = view.auto_login.strip()
    remembered = view.remembered_login.strip()
    if auto and remembered and auto.lower() != remembered.lower():
        return Decision("unknown", "error", "Состояние Steam неизвестно. Запуск отменён.")
    # MostRecent and AutoLoginUser name the account Steam would open. They are
    # not an active session while steam.exe is stopped, so they do not block
    # the assigned vault sign-in. The saved-password launch stays only when
    # that remembered name is the assigned account.
    if view.password_saved and remembered.lower() == login.lower() and (not auto or auto.lower() == login.lower()):
        return Decision("launch", "steam", "")
    return Decision("sign_in", "steam", "")


def decision_code(decision: Decision) -> str:
    if decision.action == "missing":
        return "ACCOUNT_NOT_IN_CATALOG"
    if decision.action == "vault":
        if "хранилище" in decision.message:
            return "VAULT_UNAVAILABLE"
        return "ACCOUNT_NOT_IN_VAULT"
    if decision.action == "unknown":
        return "STEAM_STATE_UNKNOWN"
    if decision.action == "other":
        return "OTHER_ACCOUNT"
    if decision.action == "cs2":
        return "CS2_ALREADY_RUNNING"
    if decision.action == "session":
        return "WINDOWS_SESSION_UNAVAILABLE"
    return ""


def _mark(trace, stage: str, *, error_code: str = "", exc_type: str = "") -> None:
    if trace is not None:
        trace.event(stage, error_code=error_code, exc_type=exc_type)


def _see_steam(trace, seen: SteamView) -> None:
    if trace is None or trace.steam_seen or seen.steam is not True:
        return
    trace.steam_seen = True
    trace.event("STEAM_PROCESS_DETECTED")


def _precheck(trace, decision: Decision) -> None:
    if trace is None or trace.precheck_done:
        return
    trace.precheck_done = True
    code = "" if decision.action in {"launch", "sign_in", "use"} else decision_code(decision)
    trace.event("PRECHECK", error_code=code)


def _outcome(login: str, status: str, message: str, error_code: str = "") -> dict:
    body = {"login": login, "status": status, "error": "" if status in {"started", "already", "ready"} else message}
    if error_code and status not in {"started", "already", "ready"}:
        body["error_code"] = error_code
    return body


def _from_decision(login: str, decision: Decision) -> dict:
    code = "" if decision.action in {"launch", "sign_in", "use"} else decision_code(decision)
    return _outcome(login, decision.status, decision.message, code)


def gui_sign_in(login: str, config, login_fn) -> dict:
    """Call the existing Steam window login. The API login path puts secrets in argv and is refused.

    The returned flag only says the window flow finished. It is not proof of the signed-in account.
    A disabled farm-panel toggle is not stored; the pressed button still requests the window login.
    """
    if config is None:
        return {"ok": False, "guard": "manual"}
    if str(getattr(config, "steam_login_mode", "gui") or "gui") == "api":
        return {"ok": False, "guard": "manual"}
    if not getattr(config, "steam_auto_login", False):
        copy = getattr(config, "model_copy", None)
        config = copy(update={"steam_auto_login": True}) if callable(copy) else config
        if not getattr(config, "steam_auto_login", False):
            return {"ok": False, "guard": "manual"}
    try:
        result = login_fn(login, config, switch_account=False)
    except Exception as exc:
        text = str(exc).lower()
        if "shared_secret" in text or "mafile" in text:
            return {"ok": False, "guard": "missing"}
        if "password" in text:
            return {"ok": False, "guard": "rejected"}
        if "totp" in text or "node_modules" in text or "node not on path" in text:
            return {"ok": False, "guard": "code"}
        if "unknown" in text or "still loading" in text or "did not appear" in text:
            return {"ok": False, "guard": "unknown"}
        raise
    detail = str(getattr(result, "detail", "") or "").lower()
    if "manual steam login" in detail:
        return {"ok": False, "guard": "manual"}
    if "other account" in detail:
        return {"ok": False, "guard": "other"}
    if "email" in detail:
        return {"ok": False, "guard": "email"}
    if not getattr(result, "ok", False):
        if "unknown" in detail or "still loading" in detail or "did not appear" in detail:
            return {"ok": False, "guard": "unknown"}
        if "timeout" in detail:
            return {"ok": False, "guard": "expired"}
        if "not accepted" in detail:
            return {"ok": False, "guard": "rejected"}
        if "mobile" in detail or "подтверд" in detail:
            return {"ok": False, "guard": "push"}
        return {"ok": False, "guard": "rejected"}
    return {"ok": True, "guard": ""}


def _sign_report(value) -> tuple[bool, str]:
    if isinstance(value, dict):
        return bool(value.get("ok")), str(value.get("guard") or "")
    text = str(value or "").strip().lower()
    if text == "ok":
        return True, ""
    if text in {"guard", "email", "push", "rejected", "expired", "missing", "code", "unknown", "other", "manual", "failed"}:
        return False, text
    return False, "failed"


def _guard_message(kind: str) -> str:
    if kind == "email":
        return "Нужен код из почты. Подтвердите вход вручную."
    if kind == "push":
        return "Подтвердите вход в приложении Steam."
    if kind == "rejected":
        return "Код Steam Guard не принят."
    if kind == "expired":
        return "Время подтверждения Steam Guard истекло."
    if kind == "missing":
        return "Для этого аккаунта нет кода Steam Guard."
    if kind == "code":
        return "Не удалось получить код Steam Guard."
    if kind == "unknown":
        return "Состояние окна Steam неизвестно."
    if kind == "manual":
        return "Автоввод пароля недоступен."
    if kind == "other":
        return "На компьютере уже запущен другой аккаунт"
    return "Требуется подтверждение"


def _confirmed_client(login: str, status: str, client_size, trace=None) -> dict:
    """Ready only when the CS2 client rect is exactly 1280×720. A running game at another size stays separate."""
    if client_size is None:
        return _outcome(login, status, "")
    try:
        measured = client_size()
        width, height = int(measured[0]), int(measured[1])
    except Exception:
        width = height = None
    if (width, height) == (1280, 720):
        return _outcome(login, status, "")
    if width is None or height is None:
        text = "Разрешение не подтверждено. Размер окна CS2 не получен."
    else:
        text = f"Разрешение не подтверждено. Клиент CS2 {width}×{height}, нужно 1280×720."
    _mark(trace, "LAUNCH_FAILED", error_code="CS2_RESOLUTION_UNCONFIRMED")
    return _outcome(login, "steam", text, "CS2_RESOLUTION_UNCONFIRMED")


def _finish_game(
    login: str, *, view, start_cs2, menu, pause, attempts: int, game_attempts: int, started_here: bool,
    signed_in: bool = False, client_size=None, trace=None,
) -> dict:
    """CS2 is ready only after the menu probe. A completed GUI sign-in may start the game without a registry match."""
    seen = view()
    _see_steam(trace, seen)
    if not signed_in:
        if seen.steam is None or seen.cs2 is None:
            _mark(trace, "LAUNCH_FAILED", error_code="STEAM_STATE_UNKNOWN")
            return _outcome(login, "error", "Состояние Steam неизвестно. Запуск отменён.", "STEAM_STATE_UNKNOWN")
        found = confirm_account(login, seen)
        if found == _OTHER:
            _mark(trace, "LAUNCH_FAILED", error_code="OTHER_ACCOUNT")
            return _outcome(login, "other", "На компьютере уже запущен другой аккаунт", "OTHER_ACCOUNT")
        if found != _MATCH:
            _mark(trace, "LAUNCH_FAILED", error_code="STEAM_STATE_UNKNOWN")
            return _outcome(login, "error", "Состояние Steam неизвестно. Запуск отменён.", "STEAM_STATE_UNKNOWN")
    launched_game = False
    if seen.cs2 is not True:
        if start_cs2 is None:
            _mark(trace, "LAUNCH_FAILED", error_code="CS2_NOT_RUNNING")
            return _outcome(login, "steam", "CS2 не запущена.", "CS2_NOT_RUNNING")
        _mark(trace, "CS2_START_REQUESTED")
        try:
            start_cs2()
        except Exception as exc:
            _mark(trace, "LAUNCH_FAILED", error_code="CS2_START_FAILED", exc_type=type(exc).__name__)
            return _outcome(login, "steam", "Не удалось запустить CS2.", "CS2_START_FAILED")
        launched_game = True
        appeared = False
        for _ in range(max(1, game_attempts)):
            pause(0.2)
            seen = view()
            _see_steam(trace, seen)
            if not signed_in:
                if seen.steam is None or seen.cs2 is None:
                    _mark(trace, "LAUNCH_FAILED", error_code="STEAM_STATE_UNKNOWN")
                    return _outcome(login, "error", "Состояние Steam неизвестно. Запуск отменён.", "STEAM_STATE_UNKNOWN")
                found = confirm_account(login, seen)
                if found == _OTHER:
                    _mark(trace, "LAUNCH_FAILED", error_code="OTHER_ACCOUNT")
                    return _outcome(login, "other", "На компьютере уже запущен другой аккаунт", "OTHER_ACCOUNT")
                if found != _MATCH:
                    _mark(trace, "LAUNCH_FAILED", error_code="STEAM_STATE_UNKNOWN")
                    return _outcome(login, "error", "Состояние Steam неизвестно. Запуск отменён.", "STEAM_STATE_UNKNOWN")
            if seen.cs2 is True:
                appeared = True
                break
        if not appeared:
            _mark(trace, "LAUNCH_FAILED", error_code="CS2_PROCESS_MISSING")
            return _outcome(login, "steam", "Процесс CS2 не появился.", "CS2_PROCESS_MISSING")
    state = "unknown" if menu is None else str(menu() or "unknown")
    if state == "ready" and not started_here and not launched_game:
        _mark(trace, "CS2_READY")
        return _confirmed_client(login, "already", client_size, trace)
    if state == "ready":
        _mark(trace, "CS2_READY")
        return _confirmed_client(login, "ready", client_size, trace)
    if state == "occluded":
        _mark(trace, "LAUNCH_FAILED", error_code="CS2_WINDOW_OCCLUDED")
        return _outcome(login, "steam", "Окно CS2 перекрыто.", "CS2_WINDOW_OCCLUDED")
    if state == "exited":
        _mark(trace, "LAUNCH_FAILED", error_code="CS2_PROCESS_EXITED")
        return _outcome(login, "steam", "Процесс CS2 завершился.", "CS2_PROCESS_EXITED")
    _mark(trace, "LAUNCH_FAILED", error_code="CS2_MENU_UNCONFIRMED")
    return _outcome(login, "steam", "CS2 запущена, главное меню не подтверждено.", "CS2_MENU_UNCONFIRMED")


def run_saved_account(
    login: str, *, view, start_steam, sign_in, pause, attempts: int = 8, start_cs2=None, menu=None,
    game_attempts: int | None = None, client_size=None, trace=None,
) -> dict:
    """Sign in with the saved Steam session or the local vault, then start CS2 and wait for the menu.

    A completed GUI sign-in of this account is enough to send ``-applaunch 730``.
    An already running session still needs a fresh identity match. The window success
    flag is not the CS2 menu confirmation.
    """
    from modules.fleet_agent.launch_trace import active_trace, steam_error_code
    if trace is None:
        trace = active_trace()
    login = login.strip()
    game_attempts = attempts if game_attempts is None else game_attempts
    seen = view()
    _see_steam(trace, seen)
    first = decide(login, seen)
    _precheck(trace, first)
    if first.action == "use":
        return _finish_game(
            login, view=view, start_cs2=start_cs2, menu=menu, pause=pause,
            attempts=attempts, game_attempts=game_attempts, started_here=False,
            client_size=client_size, trace=trace,
        )
    if first.action not in {"launch", "sign_in"}:
        _mark(trace, "LAUNCH_FAILED", error_code=decision_code(first))
        return _from_decision(login, first)
    if first.action == "sign_in" and sign_in is None:
        _mark(trace, "LAUNCH_FAILED", error_code="SIGN_IN_UNAVAILABLE")
        return _outcome(login, "error", "Автоввод пароля недоступен.", "SIGN_IN_UNAVAILABLE")
    seen = view()
    _see_steam(trace, seen)
    second = decide(login, seen)
    if second.action == "use":
        return _finish_game(
            login, view=view, start_cs2=start_cs2, menu=menu, pause=pause,
            attempts=attempts, game_attempts=game_attempts, started_here=False,
            client_size=client_size, trace=trace,
        )
    if second.action != first.action:
        _mark(trace, "LAUNCH_FAILED", error_code=decision_code(second))
        return _from_decision(login, second)
    _mark(trace, "STEAM_START_REQUESTED")
    try:
        start_steam()
    except Exception as exc:
        code = steam_error_code(exc)
        _mark(trace, "LAUNCH_FAILED", error_code=code, exc_type=type(exc).__name__)
        return _outcome(login, "error", "Не удалось запустить Steam.", code)
    _mark(trace, "STEAM_START_RETURNED")
    guard = ""
    if first.action == "sign_in":
        _mark(trace, "LOGIN_STARTED")
        try:
            window_ok, guard = _sign_report(sign_in(login))
        except Exception as exc:
            _mark(trace, "LAUNCH_FAILED", error_code="LOGIN_FAILED", exc_type=type(exc).__name__)
            return _outcome(login, "error", "Не удалось ввести данные входа.", "LOGIN_FAILED")
        if guard == "other":
            _mark(trace, "LAUNCH_FAILED", error_code="OTHER_ACCOUNT")
            return _outcome(login, "other", _guard_message("other"), "OTHER_ACCOUNT")
        if not window_ok:
            _mark(trace, "LAUNCH_FAILED", error_code="LOGIN_NOT_CONFIRMED")
            return _outcome(login, "guard", _guard_message(guard), "LOGIN_NOT_CONFIRMED")
        _mark(trace, "LOGIN_CONFIRMED")
        return _finish_game(
            login, view=view, start_cs2=start_cs2, menu=menu, pause=pause,
            attempts=attempts, game_attempts=game_attempts, started_here=True,
            signed_in=True, client_size=client_size, trace=trace,
        )
    for _ in range(max(1, attempts)):
        pause(0.2)
        seen = view()
        _see_steam(trace, seen)
        if seen.steam is None or seen.cs2 is None:
            _mark(trace, "LAUNCH_FAILED", error_code="STEAM_STATE_UNKNOWN")
            return _outcome(login, "error", "Состояние Steam неизвестно. Запуск отменён.", "STEAM_STATE_UNKNOWN")
        found = confirm_account(login, seen)
        if found == _MATCH:
            return _finish_game(
                login, view=view, start_cs2=start_cs2, menu=menu, pause=pause,
                attempts=attempts, game_attempts=game_attempts, started_here=True,
                client_size=client_size, trace=trace,
            )
        if found == _OTHER:
            _mark(trace, "LAUNCH_FAILED", error_code="OTHER_ACCOUNT")
            return _outcome(login, "other", "На компьютере уже запущен другой аккаунт", "OTHER_ACCOUNT")
        if seen.cs2:
            _mark(trace, "LAUNCH_FAILED", error_code="CS2_ALREADY_RUNNING")
            return _outcome(login, "error", "CS2 запущена. Запуск аккаунта отменён.", "CS2_ALREADY_RUNNING")
    _mark(trace, "LAUNCH_FAILED", error_code="LOGIN_NOT_CONFIRMED")
    return _outcome(login, "guard", _guard_message(guard), "LOGIN_NOT_CONFIRMED")


class LaunchDesk:
    """One launch at a time. A finished operation id is answered from memory."""

    def __init__(self, *, agent_id: str = "", journal=None) -> None:
        self.agent_id = agent_id
        self.journal = journal
        self._lock = threading.Lock()
        self._done: dict[str, dict] = {}
        self._running = ""
        self._pending: dict | None = None

    def _trace(self, operation_id: str, login: str):
        if self.journal is None:
            return None
        from modules.fleet_agent.launch_trace import LaunchTrace
        return LaunchTrace(self.journal, operation_id, self.agent_id, login)

    def _stored(self, operation_id: str, login: str, result: dict, trace) -> dict:
        status = str(result.get("status") or "error")
        code = ""
        stage = ""
        if trace is not None:
            code = str(trace.error_code or result.get("error_code") or "")
            stage = trace.diagnostic_stage()
        stored = {
            "operation_id": operation_id,
            "login": login,
            "status": status,
            "error": str(result.get("error") or ""),
            "stage": stage,
            "error_code": code,
        }
        step = str(result.get("lobby_step") or "")
        if step:
            stored["lobby_step"] = step
            stored["lobby_error"] = str(result.get("lobby_error") or "")
        return stored

    def accept(self, bundle: dict, runner) -> None:
        operation_id = str(bundle.get("operation_id") or "").strip()
        login = str(bundle.get("login") or "").strip()
        if not operation_id or not login or any(ord(char) < 32 for char in operation_id + login):
            return
        with self._lock:
            remembered = self._done.get(operation_id)
            if remembered is not None:
                self._pending = dict(remembered)
                return
            if self._running:
                if self._running == operation_id:
                    return
                trace = self._trace(operation_id, login)
                if trace is not None:
                    trace.event("LAUNCH_RECEIVED")
                    trace.event("LAUNCH_FAILED", error_code="LAUNCH_BUSY")
                busy = self._stored(operation_id, login, {
                    "status": "error",
                    "error": "На этом компьютере уже выполняется запуск.",
                    "error_code": "LAUNCH_BUSY",
                }, trace)
                self._done[operation_id] = busy
                self._pending = dict(busy)
                return
            self._running = operation_id
        trace = self._trace(operation_id, login)
        if trace is not None:
            trace.event("LAUNCH_RECEIVED")
            trace.event("LAUNCH_ACCEPTED")

        def work() -> None:
            from modules.fleet_agent.launch_trace import activate_trace, reset_trace, steam_error_code
            token = activate_trace(trace) if trace is not None else None
            try:
                if trace is not None:
                    trace.event("RUN_STARTED")
                try:
                    result = runner(login, operation_id)
                    if not isinstance(result, dict):
                        raise TypeError("launch result")
                    status = str(result.get("status") or "error")
                    if trace is not None and status in {"ready", "already", "started"}:
                        trace.event("LAUNCH_COMPLETED")
                    elif trace is not None:
                        trace.event(
                            "LAUNCH_FAILED",
                            error_code=str(result.get("error_code") or trace.error_code or "LAUNCH_FAILED"),
                        )
                    stored = self._stored(operation_id, login, result, trace)
                except Exception as exc:
                    if trace is not None:
                        trace.event(
                            "LAUNCH_FAILED",
                            error_code=steam_error_code(exc),
                            exc_type=type(exc).__name__,
                        )
                    stored = self._stored(operation_id, login, {
                        "status": "error",
                        "error": "Не удалось запустить аккаунт.",
                        "error_code": "" if trace is None else trace.error_code,
                    }, trace)
            finally:
                if token is not None:
                    reset_trace(token)
            with self._lock:
                self._done[operation_id] = stored
                self._pending = dict(stored)
                if self._running == operation_id:
                    self._running = ""

        threading.Thread(target=work, daemon=True).start()

    def unsent(self) -> dict | None:
        with self._lock:
            return dict(self._pending) if self._pending else None

    def ack(self, operation_id: str) -> None:
        with self._lock:
            if self._pending and self._pending.get("operation_id") == operation_id:
                self._pending = None
