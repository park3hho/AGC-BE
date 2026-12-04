"""설정 › 투자 설명 — 투자 설명 HTML 발표 자료를 로그인한 사용자에게만 내려준다 (2026-12-05).
파일은 /private/docs/invest.html (git 밖, 공개 /files 아님)."""
import os

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse

from core.auth_deps import require_auth

router = APIRouter(prefix="/invest-deck", tags=["InvestDeck"])
_PATH = os.path.join(os.getenv("PRIVATE_DIR", "/private"), "docs", "invest.html")


@router.get("", response_class=HTMLResponse)
async def invest_deck(auth=Depends(require_auth)):
    if not os.path.exists(_PATH):
        raise HTTPException(status_code=404, detail="투자 설명 자료 없음")
    with open(_PATH, encoding="utf-8") as f:
        return HTMLResponse(f.read(), headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
