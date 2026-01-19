from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List

from app.database import get_db

router = APIRouter(prefix="/admin", tags=["admin"])


class AdminUserOut(BaseModel):
    id: int
    email: str
    fullName: str | None = None
    isAdmin: bool
    createdAt: str


@router.get("/users", response_model=List[AdminUserOut])
def list_users():
    with get_db() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_users (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              email TEXT NOT NULL UNIQUE,
              password_hash TEXT NOT NULL,
              full_name TEXT,
              is_admin INTEGER NOT NULL DEFAULT 0,
              created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            )
            """
        )

        rows = db.execute(
            """
            SELECT id, email, full_name, is_admin, created_at
            FROM auth_users
            ORDER BY is_admin DESC, id DESC
            """
        ).fetchall()

        return [
            AdminUserOut(
                id=r["id"],
                email=r["email"],
                fullName=r.get("full_name"),
                isAdmin=bool(r.get("is_admin")),
                createdAt=r.get("created_at"),
            )
            for r in rows
        ]


@router.delete("/users/{user_id}")
def delete_user(user_id: int):
    with get_db() as db:
        row = db.execute(
            "SELECT id, is_admin FROM auth_users WHERE id = ?",
            (user_id,),
        ).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="User not found")

        if bool(row.get("is_admin")):
            raise HTTPException(status_code=403, detail="Cannot delete admin user")

        cur = db.execute("DELETE FROM auth_users WHERE id = ?", (user_id,))
        db.commit()

        return {"deleted": bool(cur.rowcount or 0)}
