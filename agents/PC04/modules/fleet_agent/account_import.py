"""Save one account into this computer's existing vault. No Steam or CS2 control."""
from __future__ import annotations

from pathlib import Path

from modules.vault.store import AccountExistsError, VaultError, store_account_secrets, vault_login_names


def apply_account_import(catalog, bundle: dict, *, vault_path: Path | None = None,
                         index_path: Path | None = None, key_path: Path | None = None) -> dict:
    """Confirm only after the vault write. The result contains no secret."""
    operation_id = str(bundle.get("operation_id") or "").strip()
    login = str(bundle.get("login") or "").strip()
    account_name = str(bundle.get("account_name") or "").strip()
    failed = {"operation_id": operation_id, "saved": False, "login": login, "error": ""}
    if catalog is None:
        failed["error"] = "На этом компьютере нет каталога."
        return failed
    if not operation_id or not login or account_name.lower() != login.lower():
        failed["error"] = "Данные аккаунта неполные."
        return failed
    previous = catalog.import_login(operation_id)
    if previous:
        if previous.lower() != login.lower():
            failed["error"] = "Эта операция уже использована."
            return failed
        failed["saved"] = True
        failed["error"] = ""
        failed["login"] = previous
        return failed
    _names, code = vault_login_names(vault_path, key_path)
    if code in {"bad_key", "corrupt", "unreadable"}:
        failed["error"] = "Защищённое хранилище недоступно."
        return failed
    try:
        names, fresh = vault_login_names(vault_path, key_path)
        if login.lower() in {item.lower() for item in names}:
            catalog.ensure_login(login)
            failed["error"] = "Такой аккаунт уже сохранён на этом компьютере."
            return failed
        del fresh
        store_account_secrets(
            login=login,
            password=str(bundle.get("password") or ""),
            shared_secret=str(bundle.get("shared_secret") or ""),
            identity_secret=str(bundle.get("identity_secret") or ""),
            vault_path=vault_path,
            index_path=index_path,
            key_path=key_path,
        )
        catalog.finish_import(operation_id, login)
    except AccountExistsError:
        catalog.ensure_login(login)
        failed["error"] = "Такой аккаунт уже сохранён на этом компьютере."
        return failed
    except (VaultError, OSError, ValueError):
        failed["error"] = "Не удалось сохранить аккаунт."
        return failed
    return {"operation_id": operation_id, "saved": True, "login": login, "error": ""}
