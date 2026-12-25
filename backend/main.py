import json, os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from .database import get_db
from .models import User, Paper, Problem, Submission, TrackActivity, SavedJob, ColdMail
from .auth import (
    hash_password, verify_password, create_access_token,
    get_current_user_optional, require_user, require_admin, check_tier_access
)
from .seed import seed_database, DATA_DIR
from .runner import execute_submission

FRONTEND_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend", "index.html")


@asynccontextmanager
async def lifespan(app: FastAPI):
    seed_database()
    yield


app = FastAPI(title="PaperCode Full-Stack API", version="2.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class StudentRegisterReq(BaseModel):
    username: str
    email: str
    password: str


class LoginReq(BaseModel):
    email: str = ""
    identifier: str = ""
    password: str


class RunSubmissionReq(BaseModel):
    paper_slug: str
    problem_id: str
    code: str


class CompleteProgressReq(BaseModel):
    paper_slug: str
    problem_id: str
    code: str = ""
    track_id: str = ""


class TrackVisitReq(BaseModel):
    track_id: str
    paper_slug: str = ""
    problem_id: str = ""


class SyncBatchReq(BaseModel):
    solved_tasks: list[str] = []
    track_visits: list[TrackVisitReq] = []


class ColdMailReq(BaseModel):
    target: str
    subject: str
    body: str


class TierUpdateReq(BaseModel):
    tier: str


def _user_solved_task_ids(db: Session, user_id: int) -> list[str]:
    rows = db.query(Submission.paper_slug, Submission.problem_id).filter(
        Submission.user_id == user_id,
        Submission.passed == True,
    ).distinct().all()
    return [f"{r[0]}__{r[1]}" for r in rows]


def _user_track_history(db: Session, user_id: int) -> tuple[dict, list[dict]]:
    activities = (
        db.query(TrackActivity)
        .filter(TrackActivity.user_id == user_id)
        .order_by(TrackActivity.created_at.desc())
        .limit(200)
        .all()
    )
    track_map: dict[str, dict] = {}
    activity_log: list[dict] = []

    for act in activities:
        ts = act.created_at.isoformat() if act.created_at else ""
        if act.track_id not in track_map:
            track_map[act.track_id] = {
                "track_id": act.track_id,
                "last_active": ts,
                "visited_papers": [],
                "solved_tasks": [],
            }
        entry = track_map[act.track_id]
        if act.paper_slug and act.paper_slug not in entry["visited_papers"]:
            entry["visited_papers"].append(act.paper_slug)
        if act.action == "solved" and act.paper_slug and act.problem_id:
            tid = f"{act.paper_slug}__{act.problem_id}"
            if tid not in entry["solved_tasks"]:
                entry["solved_tasks"].append(tid)
        if len(activity_log) < 50:
            activity_log.append({
                "track_id": act.track_id,
                "paper_slug": act.paper_slug,
                "problem_id": act.problem_id,
                "action": act.action,
                "timestamp": ts,
            })

    return track_map, activity_log


def _serialize_user(db: Session, user: User) -> dict:
    solved_ids = _user_solved_task_ids(db, user.id)
    track_history, activity_log = _user_track_history(db, user.id)
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": user.role,
        "tier": user.tier,
        "xp": user.xp,
        "streak_days": user.streak_days,
        "created_at": user.created_at.isoformat() if user.created_at else "",
        "solved_tasks": solved_ids,
        "track_history": track_history,
        "activity_log": activity_log,
    }


def _find_user_by_identifier(db: Session, raw_ident: str) -> User | None:
    ident = (raw_ident or "").strip().lower()
    if not ident:
        return None
    return db.query(User).filter(
        (func.lower(User.email) == ident) | (func.lower(User.username) == ident)
    ).first()


@app.get("/")
def serve_frontend():
    return FileResponse(FRONTEND_FILE)


@app.get("/api/health")
def health_check():
    return {"status": "ok", "service": "papercode-fullstack"}


# =========================================================================
# AUTHENTICATION: OPTIONAL STUDENT REGISTER/LOGIN & DEDICATED ADMIN LOGIN
# =========================================================================
@app.post("/api/auth/student/register")
@app.post("/api/auth/register")
def student_register(req: StudentRegisterReq, db: Session = Depends(get_db)):
    username = req.username.strip()
    email = req.email.strip().lower()
    if len(username) < 2:
        raise HTTPException(status_code=400, detail="Username must be at least 2 characters")
    if "@" not in email or "." not in email:
        raise HTTPException(status_code=400, detail="Please enter a valid email address")
    if len(req.password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
    if db.query(User).filter((func.lower(User.email) == email) | (func.lower(User.username) == username.lower())).first():
        raise HTTPException(status_code=400, detail="Username or email is already registered")

    user = User(
        username=username,
        email=email,
        password_hash=hash_password(req.password),
        role="student",
        tier="free",
        xp=0,
        streak_days=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_access_token(user.id, user.username, user.tier, user.role)
    return {"access_token": token, "user": _serialize_user(db, user)}


@app.post("/api/auth/student/login")
def student_login(req: LoginReq, db: Session = Depends(get_db)):
    ident = (req.identifier or req.email or "").strip()
    user = _find_user_by_identifier(db, ident)
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email/username or password")
    if user.role != "student":
        raise HTTPException(status_code=403, detail="Administrator accounts must sign in through the Admin Login tab")
    token = create_access_token(user.id, user.username, user.tier, user.role)
    return {"access_token": token, "user": _serialize_user(db, user)}


@app.post("/api/auth/admin/login")
def admin_login(req: LoginReq, db: Session = Depends(get_db)):
    ident = (req.identifier or req.email or "").strip()
    user = _find_user_by_identifier(db, ident)
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid admin email/username or password")
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="This account does not have administrator privileges")
    token = create_access_token(user.id, user.username, user.tier, user.role)
    return {"access_token": token, "user": _serialize_user(db, user)}


@app.get("/api/auth/me")
def get_me(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return {"user": _serialize_user(db, user)}


@app.get("/api/profile/history")
def get_profile_history(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return {"user": _serialize_user(db, user)}


# =========================================================================
# PAPERS, SUBMISSIONS & STUDENT TRACKS HISTORY
# =========================================================================
@app.get("/api/papers")
def list_papers(user: User | None = Depends(get_current_user_optional), db: Session = Depends(get_db)):
    user_tier = "pro" if (user and user.role == "admin") else (user.tier if user else "free")
    solved_set = set()
    if user:
        rows = db.query(Submission.paper_slug, Submission.problem_id).filter(
            Submission.user_id == user.id, Submission.passed == True
        ).all()
        solved_set = {(r[0], r[1]) for r in rows}

    papers = db.query(Paper).all()
    out = []
    for p in papers:
        out.append({
            "slug": p.slug,
            "title": p.title,
            "authors": p.authors,
            "year": p.year,
            "category": p.category,
            "track": p.track,
            "tier": p.tier,
            "difficulty": p.difficulty,
            "equation": p.equation,
            "abstract": p.abstract,
            "unlocked": check_tier_access(user_tier, p.tier),
            "problems_count": len(p.problems),
            "solved_count": sum(1 for pr in p.problems if (p.slug, pr.problem_id) in solved_set),
        })
    return {"papers": out}


@app.get("/api/papers/{slug}/problems/{problem_id}")
def get_problem(slug: str, problem_id: str, user: User | None = Depends(get_current_user_optional), db: Session = Depends(get_db)):
    paper = db.query(Paper).filter(Paper.slug == slug).first()
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")
    user_tier = "pro" if (user and user.role == "admin") else (user.tier if user else "free")
    if not check_tier_access(user_tier, paper.tier):
        raise HTTPException(status_code=403, detail=f"Requires {paper.tier.upper()} plan")
    prob = db.query(Problem).filter(Problem.paper_id == paper.id, Problem.problem_id == problem_id).first()
    if not prob:
        raise HTTPException(status_code=404, detail="Problem not found")
    return {
        "paper": {"slug": paper.slug, "title": paper.title, "equation": paper.equation},
        "problem": {
            "problem_id": prob.problem_id,
            "title": prob.title,
            "description": prob.description,
            "expected_shape": prob.expected_shape,
            "hint": prob.hint,
            "starter_code": prob.starter_code,
        },
    }


@app.post("/api/submissions/run")
def run_submission(req: RunSubmissionReq, user: User | None = Depends(get_current_user_optional), db: Session = Depends(get_db)):
    paper = db.query(Paper).filter(Paper.slug == req.paper_slug).first()
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")
    prob = db.query(Problem).filter(Problem.paper_id == paper.id, Problem.problem_id == req.problem_id).first()
    if not prob:
        raise HTTPException(status_code=404, detail="Problem not found")

    result = execute_submission(req.code, prob.unit_tests)
    xp_awarded = 0
    if user:
        already_passed = db.query(Submission).filter(
            Submission.user_id == user.id,
            Submission.paper_slug == req.paper_slug,
            Submission.problem_id == req.problem_id,
            Submission.passed == True,
        ).first()
        db.add(Submission(
            user_id=user.id,
            paper_slug=req.paper_slug,
            problem_id=req.problem_id,
            code=req.code,
            passed=result["passed"],
            runtime_ms=result["runtime_ms"],
            output=result["output"],
        ))
        if result["passed"] and not already_passed:
            user.xp += 50
            xp_awarded = 50
            db.add(TrackActivity(
                user_id=user.id,
                track_id=paper.track or "Fundamentals",
                paper_slug=req.paper_slug,
                problem_id=req.problem_id,
                action="solved",
            ))
        db.commit()

    return {**result, "xp_awarded": xp_awarded}


@app.post("/api/progress/complete")
def mark_progress_complete(req: CompleteProgressReq, user: User = Depends(require_user), db: Session = Depends(get_db)):
    paper = db.query(Paper).filter(Paper.slug == req.paper_slug).first()
    track_id = req.track_id or (paper.track if paper else "Fundamentals")
    already = db.query(Submission).filter(
        Submission.user_id == user.id,
        Submission.paper_slug == req.paper_slug,
        Submission.problem_id == req.problem_id,
        Submission.passed == True,
    ).first()
    xp_awarded = 0
    if not already:
        db.add(Submission(
            user_id=user.id,
            paper_slug=req.paper_slug,
            problem_id=req.problem_id,
            code=req.code or "# passed in-browser",
            passed=True,
            runtime_ms=0,
            output="Passed",
        ))
        db.add(TrackActivity(
            user_id=user.id,
            track_id=track_id,
            paper_slug=req.paper_slug,
            problem_id=req.problem_id,
            action="solved",
        ))
        user.xp += 50
        xp_awarded = 50
        db.commit()
        db.refresh(user)
    return {"xp_awarded": xp_awarded, "user": _serialize_user(db, user)}


@app.post("/api/progress/track-visit")
def record_track_visit(req: TrackVisitReq, user: User = Depends(require_user), db: Session = Depends(get_db)):
    track_id = (req.track_id or "").strip()
    if not track_id:
        raise HTTPException(status_code=400, detail="track_id is required")
    db.add(TrackActivity(
        user_id=user.id,
        track_id=track_id,
        paper_slug=req.paper_slug or "",
        problem_id=req.problem_id or "",
        action="visited",
    ))
    db.commit()
    return {"status": "recorded", "user": _serialize_user(db, user)}


@app.post("/api/progress/sync-batch")
def sync_guest_progress_batch(req: SyncBatchReq, user: User = Depends(require_user), db: Session = Depends(get_db)):
    paper_tracks = {p.slug: p.track for p in db.query(Paper.slug, Paper.track).all()}
    existing_solved = set(_user_solved_task_ids(db, user.id))
    added_count = 0
    for full_id in req.solved_tasks:
        if "__" not in full_id or full_id in existing_solved:
            continue
        slug, pid = full_id.split("__", 1)
        db.add(Submission(
            user_id=user.id,
            paper_slug=slug,
            problem_id=pid,
            code="# synced from guest session",
            passed=True,
            runtime_ms=0,
            output="Passed",
        ))
        db.add(TrackActivity(
            user_id=user.id,
            track_id=paper_tracks.get(slug, "Fundamentals"),
            paper_slug=slug,
            problem_id=pid,
            action="solved",
        ))
        existing_solved.add(full_id)
        user.xp += 50
        added_count += 1

    for tv in req.track_visits[:30]:
        if tv.track_id:
            db.add(TrackActivity(
                user_id=user.id,
                track_id=tv.track_id,
                paper_slug=tv.paper_slug or "",
                problem_id=tv.problem_id or "",
                action="visited",
            ))

    db.commit()
    db.refresh(user)
    return {"synced_tasks": added_count, "user": _serialize_user(db, user)}


@app.get("/api/roadmaps")
def get_roadmaps():
    with open(os.path.join(DATA_DIR, "roadmaps.json"), "r", encoding="utf-8") as f:
        return {"roadmaps": json.load(f)}


@app.get("/api/jobs")
def get_jobs():
    with open(os.path.join(DATA_DIR, "jobs.json"), "r", encoding="utf-8") as f:
        return {"jobs": json.load(f)}


@app.get("/api/professors")
def get_professors(user: User = Depends(require_user)):
    if user.role != "admin" and not check_tier_access(user.tier, "pro"):
        raise HTTPException(status_code=403, detail="Professor database requires Pro tier")
    with open(os.path.join(DATA_DIR, "professors.json"), "r", encoding="utf-8") as f:
        return {"professors": json.load(f)}


@app.get("/api/leaderboard")
def get_leaderboard(db: Session = Depends(get_db)):
    students = db.query(User).filter(User.role == "student").order_by(User.xp.desc(), User.id.asc()).limit(100).all()
    board = []
    for u in students:
        solved_count = len(_user_solved_task_ids(db, u.id))
        board.append({
            "id": u.id,
            "username": u.username,
            "xp": u.xp,
            "solved": solved_count,
            "tier": u.tier,
            "streak_days": u.streak_days,
        })
    return {"leaderboard": board}


@app.post("/api/cold-mails")
def save_cold_mail(req: ColdMailReq, user: User = Depends(require_user), db: Session = Depends(get_db)):
    mail = ColdMail(user_id=user.id, target=req.target, subject=req.subject, body=req.body)
    db.add(mail)
    db.commit()
    db.refresh(mail)
    return {"id": mail.id, "target": mail.target, "subject": mail.subject}


@app.get("/api/cold-mails")
def list_cold_mails(user: User = Depends(require_user), db: Session = Depends(get_db)):
    mails = db.query(ColdMail).filter(ColdMail.user_id == user.id).order_by(ColdMail.created_at.desc()).all()
    return {"cold_mails": [{"id": m.id, "target": m.target, "subject": m.subject, "body": m.body} for m in mails]}


# =========================================================================
# PROTECTED ADMIN CMS ENDPOINTS (Papers, Micro-Tasks & Real Student Mgmt)
# =========================================================================
class ProblemIn(BaseModel):
    problem_id: str
    order_index: int = 1
    title: str
    description: str
    expected_shape: str
    hint: str = ""
    starter_code: str
    solution_code: str
    unit_tests: str


class PaperCreateReq(BaseModel):
    slug: str
    title: str
    authors: str
    year: int
    category: str
    track: str
    tier: str = "free"
    difficulty: str = "Medium"
    equation: str
    abstract: str
    problems: list[ProblemIn] | None = None


def _sync_paper_json(paper: Paper):
    payload = {
        "slug": paper.slug, "title": paper.title, "authors": paper.authors, "year": paper.year,
        "category": paper.category, "track": paper.track, "tier": paper.tier, "difficulty": paper.difficulty,
        "equation": paper.equation, "abstract": paper.abstract,
        "problems": [{
            "problem_id": pr.problem_id, "order_index": pr.order_index, "title": pr.title,
            "description": pr.description, "expected_shape": pr.expected_shape, "hint": pr.hint,
            "starter_code": pr.starter_code, "solution_code": pr.solution_code, "unit_tests": pr.unit_tests
        } for pr in paper.problems]
    }
    os.makedirs(os.path.join(DATA_DIR, "papers"), exist_ok=True)
    with open(os.path.join(DATA_DIR, "papers", f"{paper.slug}.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


@app.get("/api/admin/stats")
def admin_stats(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return {
        "papers_count": db.query(Paper).count(),
        "problems_count": db.query(Problem).count(),
        "students_count": db.query(User).filter(User.role == "student").count(),
        "submissions_count": db.query(Submission).count(),
    }


@app.get("/api/admin/students")
def admin_list_students(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    students = db.query(User).filter(User.role == "student").order_by(User.created_at.desc()).all()
    out = []
    for s in students:
        out.append({
            "id": s.id,
            "username": s.username,
            "email": s.email,
            "tier": s.tier,
            "xp": s.xp,
            "solved": len(_user_solved_task_ids(db, s.id)),
            "created_at": s.created_at.isoformat() if s.created_at else "",
        })
    return {"students": out}


@app.patch("/api/admin/students/{user_id}/tier")
def admin_update_student_tier(user_id: int, req: TierUpdateReq, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if req.tier not in ("free", "plus", "pro"):
        raise HTTPException(status_code=400, detail="Tier must be free, plus, or pro")
    student = db.query(User).filter(User.id == user_id, User.role == "student").first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    student.tier = req.tier
    db.commit()
    return {"status": "updated", "id": student.id, "tier": student.tier}


@app.delete("/api/admin/students/{user_id}")
def admin_delete_student(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    student = db.query(User).filter(User.id == user_id, User.role == "student").first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    db.delete(student)
    db.commit()
    return {"status": "deleted", "id": user_id}


@app.post("/api/admin/papers")
def admin_create_paper(req: PaperCreateReq, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if db.query(Paper).filter(Paper.slug == req.slug).first():
        raise HTTPException(status_code=400, detail="Paper slug already exists")
    paper = Paper(
        slug=req.slug, title=req.title, authors=req.authors, year=req.year,
        category=req.category, track=req.track, tier=req.tier, difficulty=req.difficulty,
        equation=req.equation, abstract=req.abstract
    )
    db.add(paper)
    db.flush()
    for i, pr in enumerate(req.problems or [], start=1):
        db.add(Problem(paper_id=paper.id, problem_id=pr.problem_id, order_index=pr.order_index or i,
                       title=pr.title, description=pr.description, expected_shape=pr.expected_shape,
                       hint=pr.hint, starter_code=pr.starter_code, solution_code=pr.solution_code, unit_tests=pr.unit_tests))
    db.commit()
    db.refresh(paper)
    _sync_paper_json(paper)
    return {"status": "created", "slug": paper.slug}


@app.put("/api/admin/papers/{slug}")
def admin_update_paper(slug: str, req: PaperCreateReq, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    paper = db.query(Paper).filter(Paper.slug == slug).first()
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")
    for field in ["title", "authors", "year", "category", "track", "tier", "difficulty", "equation", "abstract"]:
        setattr(paper, field, getattr(req, field))
    if req.problems is not None:
        db.query(Problem).filter(Problem.paper_id == paper.id).delete()
        for i, pr in enumerate(req.problems, start=1):
            db.add(Problem(paper_id=paper.id, problem_id=pr.problem_id, order_index=pr.order_index or i,
                           title=pr.title, description=pr.description, expected_shape=pr.expected_shape,
                           hint=pr.hint, starter_code=pr.starter_code, solution_code=pr.solution_code, unit_tests=pr.unit_tests))
    db.commit()
    db.refresh(paper)
    _sync_paper_json(paper)
    return {"status": "updated", "slug": paper.slug}


@app.delete("/api/admin/papers/{slug}")
def admin_delete_paper(slug: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    paper = db.query(Paper).filter(Paper.slug == slug).first()
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")
    db.delete(paper)
    db.commit()
    json_fp = os.path.join(DATA_DIR, "papers", f"{slug}.json")
    if os.path.exists(json_fp):
        os.remove(json_fp)
    return {"status": "deleted", "slug": slug}
