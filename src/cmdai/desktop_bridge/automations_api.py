"""The way from the web UI to the automations, which are installed separately.

Works also without them: then it only says so and can install them.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict

from fastapi import Body, FastAPI, HTTPException, Response

from ..core import automations_part as part

_loading = threading.Lock()
_loaded_from = ""


def _page() -> Any:
    """The installed part's side of the web page, read again after an update."""
    global _loaded_from
    from ..core.components import get_component, install_stamp

    if not part.ready():
        raise HTTPException(status_code=404, detail="Automations are not installed.")
    with _loading:
        now = str(install_stamp(get_component(part.NAME), str(part.ROOT))["note"])
        if _loaded_from and now != _loaded_from:
            part.forget()
        _loaded_from = now
        try:
            return part.load("webpage")
        except ImportError as exc:
            raise HTTPException(status_code=409, detail="Update the automations: cmdai code --automations update") from exc


def register_automations(app: FastAPI) -> None:
    @app.get("/api/automations")
    def automations_status() -> Dict[str, Any]:
        return {"installed": part.ready(), "version": _page().version() if part.ready() else ""}

    @app.post("/api/automations/install")
    def automations_install() -> Dict[str, Any]:
        done, detail = (True, "") if part.ready() else part.install()
        if not done:
            raise HTTPException(status_code=400, detail=detail or "The automations could not be installed.")
        return {"detail": detail}

    @app.post("/api/automations/update")
    def automations_update(data: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
        """Look for a newer version. ``rev`` is the one the user agreed to install."""
        from ..core.updater import check_update, update_component

        if not part.ready():
            raise HTTPException(status_code=404, detail="Automations are not installed.")
        rev = str(data.get("rev") or "")
        if rev and not rev.isalnum():
            raise HTTPException(status_code=400, detail="Look for the update again.")
        if rev:
            done, detail = update_component(part.NAME, str(part.ROOT), channel="stable", rev=rev)
            if not done:
                raise HTTPException(status_code=400, detail=detail or "The update did not work.")
            return {"rev": ""}
        offer = check_update(str(part.ROOT), components=[part.NAME])
        if offer.error:
            raise HTTPException(status_code=400, detail=offer.error)
        return {"rev": offer.approved[part.NAME] if offer.items else ""}

    @app.post("/api/automations/remove")
    def automations_remove(data: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
        done, detail = part.remove(everything=data.get("everything") is True)
        if not done:
            raise HTTPException(status_code=400, detail=detail)
        return {"detail": detail}

    @app.get("/api/automations/page/{name}")
    def automations_file(name: str) -> Response:
        found = _page().file(name)
        if found is None:
            raise HTTPException(status_code=404, detail="Not found")
        return Response(found[1], media_type=found[0], headers={"Cache-Control": "no-cache"})

    @app.post("/api/automations/do/{action}")
    def automations_do(action: str, data: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
        page = _page()
        try:
            return page.answer(action, data)
        except (ValueError, OSError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc) or type(exc).__name__) from exc


def start_when_due() -> None:
    """While the web UI is open, start automations at their time like the terminal does."""
    def _watch() -> None:
        pause = threading.Event()
        while True:
            try:
                if part.ready():
                    automations = part.load("automations")
                    if (automations.root_dir() / "items").is_dir():
                        automations.tick()
                        part.load("cloud").update()
            except Exception:
                logging.exception("Automations check failed")
            pause.wait(20.0)

    threading.Thread(target=_watch, daemon=True, name="cmdai-automations").start()
