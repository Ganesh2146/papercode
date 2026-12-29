import glob, json, os
from sqlalchemy import func, inspect
from sqlalchemy.orm import Session
from .database import Base, engine, SessionLocal
from .models import Paper, Problem, User
from .auth import hash_password

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
DEFAULT_ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@papercode.in").strip().lower()
DEFAULT_ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "Admin@123").strip()


def _ensure_schema_upgrades():
    """Safely add new columns to existing PostgreSQL/SQLite tables on startup."""
    insp = inspect(engine)
    if "users" not in insp.get_table_names():
        return
    existing_cols = {c["name"] for c in insp.get_columns("users")}
    stmts = []
    if "college_id" not in existing_cols:
        stmts.append("ALTER TABLE users ADD COLUMN college_id INTEGER")
    if "roll_no" not in existing_cols:
        stmts.append("ALTER TABLE users ADD COLUMN roll_no VARCHAR(64) NOT NULL DEFAULT ''")
    if "is_active" not in existing_cols:
        stmts.append("ALTER TABLE users ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE")
    for hcol in ("leetcode_handle", "codechef_handle", "codeforces_handle", "gfg_handle"):
        if hcol not in existing_cols:
            stmts.append(f"ALTER TABLE users ADD COLUMN {hcol} VARCHAR(80) NOT NULL DEFAULT ''")
    with engine.begin() as conn:
        for sql in stmts:
            conn.exec_driver_sql(sql)
        # Ensure legacy rows never have NULL is_active or roll_no
        conn.exec_driver_sql("UPDATE users SET is_active = TRUE WHERE is_active IS NULL")
        conn.exec_driver_sql("UPDATE users SET roll_no = '' WHERE roll_no IS NULL")

    if "colleges" in insp.get_table_names():
        col_cols = {c["name"] for c in insp.get_columns("colleges")}
        c_stmts = []
        if "approved_papers_json" not in col_cols:
            c_stmts.append("ALTER TABLE colleges ADD COLUMN approved_papers_json TEXT NOT NULL DEFAULT '[]'")
        if "approved_roadmaps_json" not in col_cols:
            c_stmts.append("ALTER TABLE colleges ADD COLUMN approved_roadmaps_json TEXT NOT NULL DEFAULT '[]'")
        if "approved_features_json" not in col_cols:
            c_stmts.append("""ALTER TABLE colleges ADD COLUMN approved_features_json TEXT NOT NULL DEFAULT '{"interview":true,"jobs":true,"leaderboard":true,"qbank":true}'""")
        if c_stmts:
            with engine.begin() as conn:
                for sql in c_stmts:
                    conn.exec_driver_sql(sql)

    if "course_days" in insp.get_table_names():
        day_cols = {c["name"] for c in insp.get_columns("course_days")}
        if "module_id" not in day_cols:
            with engine.begin() as conn:
                conn.exec_driver_sql("ALTER TABLE course_days ADD COLUMN module_id INTEGER")


def seed_database(db: Session | None = None):
    Base.metadata.create_all(bind=engine)
    _ensure_schema_upgrades()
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

        # Upsert & ALWAYS sync the Main Admin account with ADMIN_EMAIL / ADMIN_PASSWORD env vars
        admin = (
            db.query(User)
            .filter((User.role == "admin") | (func.lower(User.username) == "admin") | (func.lower(User.email) == DEFAULT_ADMIN_EMAIL))
            .first()
        )
        if admin:
            admin.username = admin.username or "admin"
            admin.email = DEFAULT_ADMIN_EMAIL
            admin.password_hash = hash_password(DEFAULT_ADMIN_PASSWORD)
            admin.role = "admin"
            admin.tier = "pro"
            admin.is_active = True
        else:
            db.add(User(
                username="admin",
                email=DEFAULT_ADMIN_EMAIL,
                password_hash=hash_password(DEFAULT_ADMIN_PASSWORD),
                role="admin",
                tier="pro",
                is_active=True,
                xp=0,
                streak_days=1,
            ))

        db.commit()
    finally:
        if own_session:
            db.close()


if __name__ == "__main__":
    seed_database()
    print("Database seeded from static data/papers/*.json (admin synced, zero mock students).")
