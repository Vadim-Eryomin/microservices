"""The business directory only returns names and identifiers for the relevant workflow."""

from fastapi import APIRouter, HTTPException

from ..access import Storage, authenticated
from ..models import Coauthor, Person
from ..security import Session

router = APIRouter(tags=["Участники"])


@router.get("/reviewers")
def reviewers(edition_id: str, token: Session, storage: Storage) -> list[Person]:
    with authenticated(storage, token) as access:
        if not access.allows("review.assignment.manage", edition_id):
            raise HTTPException(403, "Нельзя назначать рецензентов в этом выпуске")
        rows = access.db.execute(
            """SELECT u.id,u.display_name FROM users u
               JOIN memberships m ON m.user_id=u.id JOIN groups g ON g.id=m.group_id
               WHERE g.edition_id IN (%s, '*')
               GROUP BY u.id
               HAVING bool_or('review.assignment.view'=ANY(g.permissions))
                  AND bool_or('review.submit'=ANY(g.permissions))
               ORDER BY u.display_name,u.id""",
            (edition_id,),
        )
        return [Person.model_validate(row) for row in rows]


@router.post("/coauthors/resolve")
def coauthor(body: Coauthor, token: Session, storage: Storage) -> Person:
    with authenticated(storage, token) as access:
        if not access.allows("proposal.submit", body.edition_id):
            raise HTTPException(403, "Недостаточно прав")
        user = access.db.execute(
            "SELECT id,display_name FROM users WHERE lower(email)=%s",
            (body.email.lower(),),
        ).fetchone()
        if not user:
            raise HTTPException(404, "Соавтору нужно зарегистрироваться с этим адресом")
        return Person.model_validate(user)
