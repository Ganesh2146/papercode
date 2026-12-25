import glob, json, os
from sqlalchemy.orm import Session
from .database import Base, engine, SessionLocal
from .models import Paper, Problem, User
from .auth import hash_password

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
DEFAULT_ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@papercode.in")
DEFAULT_ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "Admin@123")


def seed_database(db: Session | None = None):
    Base.metadata.create_all(bind=engine)
    own_session = db is None
    if own_session:
        db = SessionLocal()
    try:
        # Upsert all curated static JSON papers from data/papers/*.json
        paper_files = sorted(glob.glob(os.path.join(DATA_DIR, "papers", "*.json")))
        for fp in paper_files:
            with open(fp, "r", encoding="utf-8") as f:
                pdata = json.load(f)
            paper = db.query(Paper).filter(Paper.slug == pdata["slug"]).first()
            if not paper:
                paper = Paper(
                    slug=pdata["slug"],
                    title=pdata["title"],
                    authors=pdata["authors"],
                    year=pdata["year"],
                    category=pdata["category"],
                    track=pdata["track"],
                    tier=pdata["tier"],
                    difficulty=pdata["difficulty"],
                    equation=pdata["equation"],
                    abstract=pdata["abstract"],
                )
                db.add(paper)
                db.flush()

            for pr in pdata.get("problems", []):
                exists = db.query(Problem).filter(
                    Problem.paper_id == paper.id,
                    Problem.problem_id == pr["problem_id"],
                ).first()
                if not exists:
                    db.add(Problem(
                        paper_id=paper.id,
                        problem_id=pr["problem_id"],
                        order_index=pr.get("order_index", 1),
                        title=pr["title"],
                        description=pr["description"],
                        expected_shape=pr["expected_shape"],
                        hint=pr["hint"],
                        starter_code=pr["starter_code"],
                        solution_code=pr["solution_code"],
                        unit_tests=pr["unit_tests"],
                    ))

        # Seed ONLY the administrator account (zero mock students)
        admin = db.query(User).filter(User.email == DEFAULT_ADMIN_EMAIL).first()
        if not admin:
            db.add(User(
                username="admin",
                email=DEFAULT_ADMIN_EMAIL,
                password_hash=hash_password(DEFAULT_ADMIN_PASSWORD),
                role="admin",
                tier="pro",
                xp=0,
                streak_days=1,
            ))

        db.commit()
    finally:
        if own_session:
            db.close()


if __name__ == "__main__":
    seed_database()
    print("Database seeded from static data/papers/*.json (admin only, zero mock students).")
