"""Minimal stubs so the agent-skills UI does not break on unused features."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

router = APIRouter(tags=["stubs"])


@router.get("/api/drawings")
def list_drawings():
    return {"drawings": []}


@router.get("/api/files/uploads")
def list_uploads():
    return {"files": []}


@router.get("/api/graph/status")
def graph_status():
    return {"enabled": False, "status": "disabled"}


@router.get("/api/documents/status")
def documents_status():
    return {"enabled": False, "status": "disabled"}


@router.get("/api/documents/config")
def documents_config():
    return {"enabled": False}


@router.get("/api/admin/dashboard")
def admin_dashboard():
    return {
        "users": 0,
        "tasks": 0,
        "messages": 0,
        "enabled": False,
    }


@router.post("/api/rag/upload")
def rag_upload():
    raise HTTPException(status_code=501, detail="RAG upload is not enabled in this project")


@router.post("/api/files/upload")
def files_upload():
    raise HTTPException(status_code=501, detail="File upload is not enabled in this project")


@router.post("/api/files/load")
def files_load():
    raise HTTPException(status_code=501, detail="File load is not enabled in this project")
