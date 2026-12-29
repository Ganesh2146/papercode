import csv, io, json, os, re, secrets, urllib.request, urllib.error
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from .database import get_db
from .models import (
    College, User, Paper, Problem, Submission, TrackActivity, SavedJob, ColdMail,
    QuestionBankItem, CollegeQuestionBank, CollegeQuestionBankEntry,
    CollegeCourse, CourseModule, CourseDay, DayFeedback, AttendanceSession, AttendanceRecord, ExternalSolvedProblem
)
from .auth import (
    hash_password, verify_password, create_access_token,
    get_current_user_optional, require_user, require_admin, require_college_admin, check_tier_access
)
from .seed import seed_database, DATA_DIR
from .runner import execute_submission

FRONTEND_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend", "index.html")


@asynccontextmanager
async def lifespan(app: FastAPI):
    seed_database()
    yield


app = FastAPI(title="PaperCode Full-Stack API", version="3.0.0", lifespan=lifespan)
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


class UserAccessUpdateReq(BaseModel):
    tier: str | None = None
    is_active: bool | None = None
    role: str | None = None
    college_id: int | None = None
    roll_no: str | None = None


class CollegeCreateReq(BaseModel):
    name: str
    code: str
    city: str = ""
    tier: str = "plus"
    admin_username: str
    admin_email: str
    admin_password: str


class CollegeUpdateReq(BaseModel):
    name: str | None = None
    city: str | None = None
    tier: str | None = None
    is_active: bool | None = None


class CollegeStudentCreateReq(BaseModel):
    username: str
    email: str
    password: str
    roll_no: str = ""
    tier: str = "free"
    college_id: int | None = None


class QuestionBankItemCreateReq(BaseModel):
    question_type: str = "mcq"  # mcq | coding
    title: str
    prompt: str
    track: str = "Fundamentals"
    difficulty: str = "Medium"
    xp: int = 50
    options: list[str] = []
    correct_option: int = 0
    explanation: str = ""
    expected_shape: str = ""
    hint: str = ""
    starter_code: str = ""
    solution_code: str = ""
    unit_tests: str = ""
    college_id: int | None = None
    bank_id: int | None = None


class CollegeBankCreateReq(BaseModel):
    title: str
    description: str = ""
    is_published: bool = True
    college_id: int | None = None


class CollegeApprovalsUpdateReq(BaseModel):
    college_id: int | None = None
    approved_papers: list[str] = []
    approved_roadmaps: list[str] = []
    approved_features: dict[str, bool] = {"interview": True, "jobs": True, "leaderboard": True, "qbank": True}


class CollegeBankEntryAddReq(BaseModel):
    entry_source: str  # paper_problem | bank_item
    paper_slug: str = ""
    problem_id: str = ""
    bank_item_id: int | None = None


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


def _get_college_approvals(col: College | None) -> dict:
    default_feats = {"interview": True, "jobs": True, "leaderboard": True, "qbank": True}
    if not col:
        return {"approved_papers": [], "approved_roadmaps": [], "approved_features": default_feats}
    try:
        papers = json.loads(col.approved_papers_json or "[]")
        if not isinstance(papers, list):
            papers = []
    except Exception:
        papers = []
    try:
        roadmaps = json.loads(col.approved_roadmaps_json or "[]")
        if not isinstance(roadmaps, list):
            roadmaps = []
    except Exception:
        roadmaps = []
    try:
        feats = json.loads(col.approved_features_json or "{}")
        if not isinstance(feats, dict):
            feats = {}
    except Exception:
        feats = {}
    merged_feats = {**default_feats, **{k: bool(v) for k, v in feats.items()}}
    return {"approved_papers": papers, "approved_roadmaps": roadmaps, "approved_features": merged_feats}


def _student_college_approvals(db: Session, user: User | None) -> dict | None:
    if not user or user.role != "student" or not user.college_id:
        return None
    col = db.query(College).filter(College.id == user.college_id).first()
    return _get_college_approvals(col)


def _serialize_user(db: Session, user: User) -> dict:
    solved_ids = _user_solved_task_ids(db, user.id)
    track_history, activity_log = _user_track_history(db, user.id)
    college_name = ""
    college_approvals = None
    if user.college_id:
        col = db.query(College).filter(College.id == user.college_id).first()
        if col:
            college_name = col.name
            college_approvals = _get_college_approvals(col)
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": user.role,
        "tier": user.tier,
        "college_id": user.college_id,
        "college_name": college_name,
        "college_approvals": college_approvals,
        "roll_no": user.roll_no or "",
        "is_active": bool(user.is_active),
        "xp": user.xp,
        "streak_days": user.streak_days,
        "created_at": user.created_at.isoformat() if user.created_at else "",
        "solved_tasks": solved_ids,
        "track_history": track_history,
        "external_profiles": {
            "leetcode": user.leetcode_handle or "",
            "codechef": user.codechef_handle or "",
            "codeforces": user.codeforces_handle or "",
            "gfg": user.gfg_handle or "",
        },
        "external_solved": [
            {"platform": r.platform, "problem_key": r.problem_key, "verified_via": r.verified_via}
            for r in db.query(ExternalSolvedProblem).filter(ExternalSolvedProblem.user_id == user.id).all()
        ],
        "activity_log": activity_log,
    }


def _find_user_by_identifier(db: Session, raw_ident: str) -> User | None:
    ident = (raw_ident or "").strip().lower()
    if not ident:
        return None
    return db.query(User).filter(
        (func.lower(User.email) == ident) | (func.lower(User.username) == ident)
    ).first()


def _resolve_target_college_id(user: User, requested_college_id: int | None) -> int:
    if user.role == "college_admin":
        if not user.college_id:
            raise HTTPException(status_code=403, detail="College admin is not assigned to a college")
        if requested_college_id is not None and requested_college_id != user.college_id:
            raise HTTPException(status_code=403, detail="Cannot access another college's resources")
        return user.college_id
    if requested_college_id is None:
        raise HTTPException(status_code=400, detail="college_id is required for Main Admin")
    return requested_college_id


def _serialize_bank_item(item: QuestionBankItem, college_names: dict[int, str]) -> dict:
    try:
        opts = json.loads(item.options_json or "[]")
    except Exception:
        opts = []
    source_label = "Global Admin"
    if item.source_type == "college" and item.college_id:
        source_label = f"College: {college_names.get(item.college_id, 'Institution')}"
    return {
        "uid": f"item__{item.id}",
        "entry_source": "bank_item",
        "bank_item_id": item.id,
        "question_type": item.question_type,
        "title": item.title,
        "prompt": item.prompt,
        "track": item.track,
        "difficulty": item.difficulty,
        "xp": item.xp,
        "options": opts,
        "correct_option": item.correct_option,
        "explanation": item.explanation,
        "expected_shape": item.expected_shape,
        "hint": item.hint,
        "starter_code": item.starter_code,
        "solution_code": item.solution_code,
        "unit_tests": item.unit_tests,
        "source_type": item.source_type,
        "college_id": item.college_id,
        "source_label": source_label,
        "created_at": item.created_at.isoformat() if item.created_at else "",
    }


@app.get("/")
def serve_frontend():
    return FileResponse(FRONTEND_FILE)


@app.get("/api/health")
def health_check():
    return {"status": "ok", "service": "papercode-fullstack"}


# =========================================================================
# AUTHENTICATION: STUDENT (OPTIONAL), COLLEGE ADMIN & MAIN ADMIN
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
        is_active=True,
        xp=0,
        streak_days=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_access_token(user.id, user.username, user.tier, user.role, user.college_id)
    return {"access_token": token, "user": _serialize_user(db, user)}


@app.post("/api/auth/student/login")
def student_login(req: LoginReq, db: Session = Depends(get_db)):
    ident = (req.identifier or req.email or "").strip()
    user = _find_user_by_identifier(db, ident)
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email/username or password")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Your account has been deactivated by an administrator")
    if user.role == "admin":
        raise HTTPException(status_code=403, detail="Main Admin accounts must sign in through the Admin Login tab")
    if user.role == "college_admin":
        raise HTTPException(status_code=403, detail="College Admin accounts must sign in through the College Admin tab")
    token = create_access_token(user.id, user.username, user.tier, user.role, user.college_id)
    return {"access_token": token, "user": _serialize_user(db, user)}


@app.post("/api/auth/college-admin/login")
def college_admin_login(req: LoginReq, db: Session = Depends(get_db)):
    ident = (req.identifier or req.email or "").strip()
    user = _find_user_by_identifier(db, ident)
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid college admin email/username or password")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="This college admin account is deactivated")
    if user.role != "college_admin":
        raise HTTPException(status_code=403, detail="This account does not have College Admin privileges")
    if user.college_id:
        col = db.query(College).filter(College.id == user.college_id).first()
        if col and not col.is_active:
            raise HTTPException(status_code=403, detail="This college portal is currently suspended by Main Admin")
    token = create_access_token(user.id, user.username, user.tier, user.role, user.college_id)
    return {"access_token": token, "user": _serialize_user(db, user)}


@app.post("/api/auth/admin/login")
def admin_login(req: LoginReq, db: Session = Depends(get_db)):
    ident = (req.identifier or req.email or "").strip()
    user = _find_user_by_identifier(db, ident)
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid admin email/username or password")
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="This account does not have Main Admin privileges")
    token = create_access_token(user.id, user.username, user.tier, user.role, None)
    return {"access_token": token, "user": _serialize_user(db, user)}


@app.get("/api/auth/me")
def get_me(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return {"user": _serialize_user(db, user)}


@app.get("/api/profile/history")
def get_profile_history(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return {"user": _serialize_user(db, user)}


# =========================================================================
# PAPERS, VISIBLE TESTCASES, SUBMISSIONS & STUDENT TRACKS HISTORY
# =========================================================================
@app.get("/api/papers")
def list_papers(user: User | None = Depends(get_current_user_optional), db: Session = Depends(get_db)):
    user_tier = "pro" if (user and user.role in ("admin", "college_admin")) else (user.tier if user else "free")
    solved_set = set()
    if user:
        rows = db.query(Submission.paper_slug, Submission.problem_id).filter(
            Submission.user_id == user.id, Submission.passed == True
        ).all()
        solved_set = {(r[0], r[1]) for r in rows}

    approvals = _student_college_approvals(db, user)
    approved_paper_set = set(approvals["approved_papers"]) if approvals is not None else None

    papers = db.query(Paper).all()
    if approved_paper_set is not None:
        papers = [p for p in papers if p.slug in approved_paper_set]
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
    approvals = _student_college_approvals(db, user)
    if approvals is not None and slug not in set(approvals["approved_papers"]):
        raise HTTPException(status_code=403, detail="This paper has not been approved by your College Admin")
    paper = db.query(Paper).filter(Paper.slug == slug).first()
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")
    user_tier = "pro" if (user and user.role in ("admin", "college_admin")) else (user.tier if user else "free")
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
            "unit_tests": prob.unit_tests,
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
def get_roadmaps(user: User | None = Depends(get_current_user_optional), db: Session = Depends(get_db)):
    with open(os.path.join(DATA_DIR, "roadmaps.json"), "r", encoding="utf-8") as f:
        roadmaps = json.load(f)
    approvals = _student_college_approvals(db, user)
    if approvals is not None:
        rm_set = set(approvals["approved_roadmaps"])
        p_set = set(approvals["approved_papers"])
        filtered = []
        for rm in roadmaps:
            if rm.get("id") in rm_set:
                rm_copy = dict(rm)
                rm_copy["steps"] = [st for st in rm.get("steps", []) if st.get("paperId") in p_set]
                filtered.append(rm_copy)
        return {"roadmaps": filtered}
    return {"roadmaps": roadmaps}


@app.get("/api/jobs")
def get_jobs():
    with open(os.path.join(DATA_DIR, "jobs.json"), "r", encoding="utf-8") as f:
        return {"jobs": json.load(f)}


@app.get("/api/professors")
def get_professors(user: User = Depends(require_user)):
    if user.role not in ("admin", "college_admin") and not check_tier_access(user.tier, "pro"):
        raise HTTPException(status_code=403, detail="Professor database requires Pro tier")
    with open(os.path.join(DATA_DIR, "professors.json"), "r", encoding="utf-8") as f:
        return {"professors": json.load(f)}


@app.get("/api/leaderboard")
def get_leaderboard(user: User | None = Depends(get_current_user_optional), db: Session = Depends(get_db)):
    q = db.query(User).filter(User.role == "student", User.is_active == True)
    if user and user.role == "student" and user.college_id:
        q = q.filter(User.college_id == user.college_id)
    students = q.order_by(User.xp.desc(), User.id.asc()).limit(100).all()
    college_names = {c.id: c.name for c in db.query(College.id, College.name).all()}
    board = []
    for u in students:
        solved_count = len(_user_solved_task_ids(db, u.id))
        board.append({
            "id": u.id,
            "username": u.username,
            "xp": u.xp,
            "solved": solved_count,
            "tier": u.tier,
            "college_name": college_names.get(u.college_id, "") if u.college_id else "",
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
# GLOBAL QUESTION BANK (ALL PUBLISHED PAPERS + ALL COLLEGE/ADMIN CODING & MCQ)
# =========================================================================
@app.get("/api/question-bank/global")
def get_global_question_bank(user: User | None = Depends(get_current_user_optional), db: Session = Depends(get_db)):
    college_names = {c.id: c.name for c in db.query(College.id, College.name).all()}
    if user and user.role == "student" and user.college_id:
        banks = db.query(CollegeQuestionBank).filter(
            CollegeQuestionBank.college_id == user.college_id,
            CollegeQuestionBank.is_published == True,
        ).order_by(CollegeQuestionBank.created_at.desc()).all()
        seen = set()
        approved_qs = []
        for b in banks:
            ser = _serialize_college_bank(db, b, college_names)
            for ent in ser["entries"]:
                if ent["uid"] not in seen:
                    seen.add(ent["uid"])
                    approved_qs.append(ent)
        return {"questions": approved_qs, "total": len(approved_qs)}
    questions = []

    # 1. All custom Coding & MCQ questions from Main Admin and all Colleges
    custom_items = db.query(QuestionBankItem).order_by(QuestionBankItem.created_at.desc()).all()
    for it in custom_items:
        questions.append(_serialize_bank_item(it, college_names))

    # 2. All published Paper / Track coding problems
    papers = db.query(Paper).all()
    for p in papers:
        for pr in p.problems:
            questions.append({
                "uid": f"paper__{p.slug}__{pr.problem_id}",
                "entry_source": "paper_problem",
                "paper_slug": p.slug,
                "problem_id": pr.problem_id,
                "question_type": "coding",
                "title": pr.title,
                "prompt": pr.description,
                "track": p.track,
                "difficulty": p.difficulty,
                "xp": 50,
                "options": [],
                "correct_option": 0,
                "explanation": "",
                "expected_shape": pr.expected_shape,
                "hint": pr.hint,
                "starter_code": pr.starter_code,
                "solution_code": pr.solution_code,
                "unit_tests": pr.unit_tests,
                "source_type": "paper",
                "college_id": None,
                "source_label": f"Paper: {p.title}",
                "created_at": "",
            })

    return {"questions": questions, "total": len(questions)}


@app.post("/api/question-bank/items")
def create_question_bank_item(req: QuestionBankItemCreateReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    qtype = req.question_type.strip().lower()
    if qtype not in ("mcq", "coding"):
        raise HTTPException(status_code=400, detail="question_type must be 'mcq' or 'coding'")
    if not req.title.strip() or not req.prompt.strip():
        raise HTTPException(status_code=400, detail="Title and prompt are required")

    if qtype == "mcq":
        cleaned_opts = [o.strip() for o in req.options if str(o).strip()]
        if len(cleaned_opts) < 2:
            raise HTTPException(status_code=400, detail="MCQ requires at least 2 options")
        if req.correct_option < 0 or req.correct_option >= len(cleaned_opts):
            raise HTTPException(status_code=400, detail="correct_option index is out of range")
    else:
        cleaned_opts = []

    source_type = "college" if user.role == "college_admin" else ("college" if req.college_id else "admin")
    college_id = user.college_id if user.role == "college_admin" else req.college_id

    item = QuestionBankItem(
        question_type=qtype,
        title=req.title.strip(),
        prompt=req.prompt.strip(),
        track=req.track.strip() or "Fundamentals",
        difficulty=req.difficulty.strip() or "Medium",
        xp=max(10, int(req.xp or 50)),
        options_json=json.dumps(cleaned_opts),
        correct_option=int(req.correct_option or 0),
        explanation=req.explanation.strip(),
        expected_shape=req.expected_shape.strip(),
        hint=req.hint.strip(),
        starter_code=req.starter_code,
        solution_code=req.solution_code,
        unit_tests=req.unit_tests,
        source_type=source_type,
        college_id=college_id,
        created_by_id=user.id,
    )
    db.add(item)
    db.flush()

    # Optionally attach immediately to a target College Question Bank
    if req.bank_id:
        bank = db.query(CollegeQuestionBank).filter(CollegeQuestionBank.id == req.bank_id).first()
        if bank:
            if user.role == "college_admin" and bank.college_id != user.college_id:
                raise HTTPException(status_code=403, detail="Cannot add questions to another college's bank")
            db.add(CollegeQuestionBankEntry(
                bank_id=bank.id,
                entry_source="bank_item",
                bank_item_id=item.id,
                order_index=len(bank.entries) + 1,
            ))

    db.commit()
    db.refresh(item)
    college_names = {c.id: c.name for c in db.query(College.id, College.name).all()}
    return {"status": "created", "item": _serialize_bank_item(item, college_names)}


@app.delete("/api/question-bank/items/{item_id}")
def delete_question_bank_item(item_id: int, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    item = db.query(QuestionBankItem).filter(QuestionBankItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Question not found")
    if user.role == "college_admin" and item.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="You can only delete questions created by your college")
    db.query(CollegeQuestionBankEntry).filter(CollegeQuestionBankEntry.bank_item_id == item_id).delete()
    db.delete(item)
    db.commit()
    return {"status": "deleted", "id": item_id}


# =========================================================================
# COLLEGE QUESTION BANKS (CREATE BANKS FROM GLOBAL BANK + ADD-ON QUESTIONS)
# =========================================================================
def _serialize_college_bank(db: Session, bank: CollegeQuestionBank, college_names: dict[int, str]) -> dict:
    resolved_entries = []
    for ent in bank.entries:
        if ent.entry_source == "bank_item" and ent.bank_item_id:
            it = db.query(QuestionBankItem).filter(QuestionBankItem.id == ent.bank_item_id).first()
            if it:
                resolved_entries.append({"entry_id": ent.id, **_serialize_bank_item(it, college_names)})
        elif ent.entry_source == "paper_problem" and ent.paper_slug and ent.problem_id:
            paper = db.query(Paper).filter(Paper.slug == ent.paper_slug).first()
            if paper:
                pr = db.query(Problem).filter(Problem.paper_id == paper.id, Problem.problem_id == ent.problem_id).first()
                if pr:
                    resolved_entries.append({
                        "entry_id": ent.id,
                        "uid": f"paper__{paper.slug}__{pr.problem_id}",
                        "entry_source": "paper_problem",
                        "paper_slug": paper.slug,
                        "problem_id": pr.problem_id,
                        "question_type": "coding",
                        "title": pr.title,
                        "prompt": pr.description,
                        "track": paper.track,
                        "difficulty": paper.difficulty,
                        "xp": 50,
                        "options": [],
                        "correct_option": 0,
                        "explanation": "",
                        "expected_shape": pr.expected_shape,
                        "hint": pr.hint,
                        "starter_code": pr.starter_code,
                        "solution_code": pr.solution_code,
                        "unit_tests": pr.unit_tests,
                        "source_label": f"Paper: {paper.title}",
                    })
    return {
        "id": bank.id,
        "college_id": bank.college_id,
        "college_name": college_names.get(bank.college_id, ""),
        "title": bank.title,
        "description": bank.description,
        "is_published": bool(bank.is_published),
        "created_at": bank.created_at.isoformat() if bank.created_at else "",
        "entries_count": len(resolved_entries),
        "entries": resolved_entries,
    }


@app.get("/api/college/banks")
def list_college_banks(college_id: int | None = Query(default=None), user: User = Depends(require_user), db: Session = Depends(get_db)):
    college_names = {c.id: c.name for c in db.query(College.id, College.name).all()}
    q = db.query(CollegeQuestionBank)
    if user.role == "admin":
        if college_id is not None:
            q = q.filter(CollegeQuestionBank.college_id == college_id)
    elif user.role == "college_admin":
        q = q.filter(CollegeQuestionBank.college_id == user.college_id)
    else:
        if not user.college_id:
            return {"banks": []}
        q = q.filter(CollegeQuestionBank.college_id == user.college_id, CollegeQuestionBank.is_published == True)
    banks = q.order_by(CollegeQuestionBank.created_at.desc()).all()
    return {"banks": [_serialize_college_bank(db, b, college_names) for b in banks]}


@app.post("/api/college/banks")
def create_college_bank(req: CollegeBankCreateReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    target_cid = _resolve_target_college_id(user, req.college_id)
    if not req.title.strip():
        raise HTTPException(status_code=400, detail="Bank title is required")
    bank = CollegeQuestionBank(
        college_id=target_cid,
        title=req.title.strip(),
        description=req.description.strip(),
        is_published=bool(req.is_published),
        created_by_id=user.id,
    )
    db.add(bank)
    db.commit()
    db.refresh(bank)
    college_names = {c.id: c.name for c in db.query(College.id, College.name).all()}
    return {"status": "created", "bank": _serialize_college_bank(db, bank, college_names)}


@app.delete("/api/college/banks/{bank_id}")
def delete_college_bank(bank_id: int, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    bank = db.query(CollegeQuestionBank).filter(CollegeQuestionBank.id == bank_id).first()
    if not bank:
        raise HTTPException(status_code=404, detail="Question bank not found")
    if user.role == "college_admin" and bank.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot delete another college's question bank")
    db.delete(bank)
    db.commit()
    return {"status": "deleted", "id": bank_id}


@app.post("/api/college/banks/{bank_id}/entries")
def add_entry_to_college_bank(bank_id: int, req: CollegeBankEntryAddReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    bank = db.query(CollegeQuestionBank).filter(CollegeQuestionBank.id == bank_id).first()
    if not bank:
        raise HTTPException(status_code=404, detail="Question bank not found")
    if user.role == "college_admin" and bank.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot modify another college's question bank")

    if req.entry_source == "paper_problem":
        dup = db.query(CollegeQuestionBankEntry).filter(
            CollegeQuestionBankEntry.bank_id == bank_id,
            CollegeQuestionBankEntry.entry_source == "paper_problem",
            CollegeQuestionBankEntry.paper_slug == req.paper_slug,
            CollegeQuestionBankEntry.problem_id == req.problem_id,
        ).first()
        if dup:
            raise HTTPException(status_code=400, detail="Question is already in this bank")
        ent = CollegeQuestionBankEntry(
            bank_id=bank_id,
            entry_source="paper_problem",
            paper_slug=req.paper_slug,
            problem_id=req.problem_id,
            order_index=len(bank.entries) + 1,
        )
    elif req.entry_source == "bank_item" and req.bank_item_id:
        dup = db.query(CollegeQuestionBankEntry).filter(
            CollegeQuestionBankEntry.bank_id == bank_id,
            CollegeQuestionBankEntry.entry_source == "bank_item",
            CollegeQuestionBankEntry.bank_item_id == req.bank_item_id,
        ).first()
        if dup:
            raise HTTPException(status_code=400, detail="Question is already in this bank")
        ent = CollegeQuestionBankEntry(
            bank_id=bank_id,
            entry_source="bank_item",
            bank_item_id=req.bank_item_id,
            order_index=len(bank.entries) + 1,
        )
    else:
        raise HTTPException(status_code=400, detail="Invalid entry_source")

    db.add(ent)
    db.commit()
    db.refresh(bank)
    college_names = {c.id: c.name for c in db.query(College.id, College.name).all()}
    return {"status": "added", "bank": _serialize_college_bank(db, bank, college_names)}


@app.delete("/api/college/banks/{bank_id}/entries/{entry_id}")
def remove_entry_from_college_bank(bank_id: int, entry_id: int, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    bank = db.query(CollegeQuestionBank).filter(CollegeQuestionBank.id == bank_id).first()
    if not bank:
        raise HTTPException(status_code=404, detail="Question bank not found")
    if user.role == "college_admin" and bank.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot modify another college's question bank")
    ent = db.query(CollegeQuestionBankEntry).filter(CollegeQuestionBankEntry.id == entry_id, CollegeQuestionBankEntry.bank_id == bank_id).first()
    if not ent:
        raise HTTPException(status_code=404, detail="Entry not found")
    db.delete(ent)
    db.commit()
    return {"status": "removed", "entry_id": entry_id}


# =========================================================================
# COLLEGE CONTENT APPROVALS (PAPERS, ROADMAPS & PLATFORM MODULES)
# =========================================================================
@app.get("/api/college/approvals")
def get_college_approvals_api(college_id: int | None = Query(default=None), user: User = Depends(require_user), db: Session = Depends(get_db)):
    if user.role == "student":
        if not user.college_id:
            return {"college_id": None, "approved_papers": [], "approved_roadmaps": [], "approved_features": {"interview": True, "jobs": True, "leaderboard": True, "qbank": True}}
        target_cid = user.college_id
    else:
        target_cid = _resolve_target_college_id(user, college_id)
    col = db.query(College).filter(College.id == target_cid).first()
    if not col:
        raise HTTPException(status_code=404, detail="College not found")
    return {"college_id": col.id, "college_name": col.name, **_get_college_approvals(col)}


@app.put("/api/college/approvals")
def update_college_approvals_api(req: CollegeApprovalsUpdateReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    target_cid = _resolve_target_college_id(user, req.college_id)
    col = db.query(College).filter(College.id == target_cid).first()
    if not col:
        raise HTTPException(status_code=404, detail="College not found")
    col.approved_papers_json = json.dumps(sorted(set(str(x).strip() for x in req.approved_papers if str(x).strip())))
    col.approved_roadmaps_json = json.dumps(sorted(set(str(x).strip() for x in req.approved_roadmaps if str(x).strip())))
    default_feats = {"interview": True, "jobs": True, "leaderboard": True, "qbank": True}
    merged_feats = {**default_feats, **{k: bool(v) for k, v in (req.approved_features or {}).items() if k in default_feats}}
    col.approved_features_json = json.dumps(merged_feats)
    db.commit()
    db.refresh(col)
    return {"status": "updated", "college_id": col.id, **_get_college_approvals(col)}


# =========================================================================
# COLLEGE PANEL: STUDENT MANAGEMENT (SINGLE + EXCEL/CSV BULK UPLOAD)
# =========================================================================
@app.get("/api/college/students")
def college_list_students(college_id: int | None = Query(default=None), user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    target_cid = _resolve_target_college_id(user, college_id)
    students = db.query(User).filter(User.role == "student", User.college_id == target_cid).order_by(User.created_at.desc()).all()
    out = []
    for s in students:
        out.append({
            "id": s.id,
            "username": s.username,
            "email": s.email,
            "roll_no": s.roll_no or "",
            "tier": s.tier,
            "is_active": bool(s.is_active),
            "xp": s.xp,
            "solved": len(_user_solved_task_ids(db, s.id)),
            "college_id": s.college_id,
            "created_at": s.created_at.isoformat() if s.created_at else "",
        })
    return {"students": out, "college_id": target_cid}


@app.post("/api/college/students")
def college_create_student(req: CollegeStudentCreateReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    target_cid = _resolve_target_college_id(user, req.college_id)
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
    tier = req.tier if req.tier in ("free", "plus", "pro") else "free"
    student = User(
        username=username,
        email=email,
        password_hash=hash_password(req.password),
        role="student",
        tier=tier,
        college_id=target_cid,
        roll_no=req.roll_no.strip(),
        is_active=True,
        xp=0,
        streak_days=1,
    )
    db.add(student)
    db.commit()
    db.refresh(student)
    return {"status": "created", "student": _serialize_user(db, student)}


@app.post("/api/college/students/bulk-upload")
async def college_bulk_upload_students(
    file: UploadFile = File(...),
    college_id: int | None = Query(default=None),
    user: User = Depends(require_college_admin),
    db: Session = Depends(get_db),
):
    target_cid = _resolve_target_college_id(user, college_id)
    raw_bytes = await file.read()
    fname = (file.filename or "").lower()
    rows: list[dict] = []

    try:
        if fname.endswith(".csv"):
            text = raw_bytes.decode("utf-8-sig", errors="replace")
            reader = csv.DictReader(io.StringIO(text))
            for r in reader:
                rows.append({str(k or "").strip().lower(): str(v or "").strip() for k, v in r.items()})
        elif fname.endswith(".xlsx") or fname.endswith(".xls"):
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
            ws = wb.active
            iter_rows = list(ws.iter_rows(values_only=True))
            if not iter_rows:
                raise HTTPException(status_code=400, detail="Uploaded Excel file is empty")
            headers = [str(h or "").strip().lower() for h in iter_rows[0]]
            for r in iter_rows[1:]:
                if not any(r):
                    continue
                row_dict = {}
                for idx, h in enumerate(headers):
                    val = r[idx] if idx < len(r) else ""
                    row_dict[h] = "" if val is None else str(val).strip()
                rows.append(row_dict)
        else:
            raise HTTPException(status_code=400, detail="Please upload an Excel (.xlsx) or CSV (.csv) file")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not parse spreadsheet: {exc}")

    created = 0
    skipped = 0
    errors: list[str] = []

    for i, r in enumerate(rows, start=2):
        email = (r.get("email") or r.get("email_address") or "").strip().lower()
        username = (r.get("username") or r.get("name") or (email.split("@")[0] if "@" in email else "")).strip()
        password = (r.get("password") or "Student@123").strip()
        roll_no = (r.get("roll_no") or r.get("roll") or r.get("reg_no") or "").strip()
        tier = (r.get("tier") or "free").strip().lower()
        if tier not in ("free", "plus", "pro"):
            tier = "free"

        if not email or "@" not in email or len(username) < 2:
            errors.append(f"Row {i}: missing valid email or username")
            continue
        if len(password) < 6:
            errors.append(f"Row {i} ({email}): password must be at least 6 characters")
            continue
        exists = db.query(User).filter((func.lower(User.email) == email) | (func.lower(User.username) == username.lower())).first()
        if exists:
            skipped += 1
            continue

        db.add(User(
            username=username,
            email=email,
            password_hash=hash_password(password),
            role="student",
            tier=tier,
            college_id=target_cid,
            roll_no=roll_no,
            is_active=True,
            xp=0,
            streak_days=1,
        ))
        created += 1

    db.commit()
    return {"status": "completed", "created": created, "skipped": skipped, "errors": errors[:25]}


@app.patch("/api/college/students/{user_id}")
def college_update_student(user_id: int, req: UserAccessUpdateReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    student = db.query(User).filter(User.id == user_id, User.role == "student").first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    if user.role == "college_admin" and student.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="You can only manage students belonging to your college")
    if req.tier is not None:
        if req.tier not in ("free", "plus", "pro"):
            raise HTTPException(status_code=400, detail="Invalid tier")
        student.tier = req.tier
    if req.is_active is not None:
        student.is_active = bool(req.is_active)
    if req.roll_no is not None:
        student.roll_no = req.roll_no.strip()
    db.commit()
    return {"status": "updated", "student": _serialize_user(db, student)}


def _cleanup_user_references(db: Session, user_id: int):
    db.query(DayFeedback).filter(DayFeedback.user_id == user_id).delete(synchronize_session=False)
    db.query(AttendanceRecord).filter(AttendanceRecord.user_id == user_id).delete(synchronize_session=False)
    db.query(ExternalSolvedProblem).filter(ExternalSolvedProblem.user_id == user_id).delete(synchronize_session=False)
    db.query(Submission).filter(Submission.user_id == user_id).delete(synchronize_session=False)
    db.query(TrackActivity).filter(TrackActivity.user_id == user_id).delete(synchronize_session=False)
    db.query(SavedJob).filter(SavedJob.user_id == user_id).delete(synchronize_session=False)
    db.query(ColdMail).filter(ColdMail.user_id == user_id).delete(synchronize_session=False)
    db.query(CollegeCourse).filter(CollegeCourse.created_by_id == user_id).update({"created_by_id": None}, synchronize_session=False)
    db.query(AttendanceSession).filter(AttendanceSession.created_by_id == user_id).update({"created_by_id": None}, synchronize_session=False)
    db.query(QuestionBankItem).filter(QuestionBankItem.created_by_id == user_id).update({"created_by_id": None}, synchronize_session=False)
    db.query(CollegeQuestionBank).filter(CollegeQuestionBank.created_by_id == user_id).update({"created_by_id": None}, synchronize_session=False)


@app.delete("/api/college/students/{user_id}")
def college_delete_student(user_id: int, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    student = db.query(User).filter(User.id == user_id, User.role == "student").first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    if user.role == "college_admin" and student.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="You can only delete students belonging to your college")
    _cleanup_user_references(db, student.id)
    db.delete(student)
    db.commit()
    return {"status": "deleted", "id": user_id}


# =========================================================================
# PROTECTED MAIN ADMIN CMS ENDPOINTS (COLLEGES, ALL USERS, PAPERS & TASKS)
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
        "custom_questions_count": db.query(QuestionBankItem).count(),
        "colleges_count": db.query(College).count(),
        "students_count": db.query(User).filter(User.role == "student").count(),
        "college_admins_count": db.query(User).filter(User.role == "college_admin").count(),
        "submissions_count": db.query(Submission).count(),
    }


@app.get("/api/admin/colleges")
def admin_list_colleges(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    colleges = db.query(College).order_by(College.created_at.desc()).all()
    out = []
    for c in colleges:
        c_admins = db.query(User).filter(User.college_id == c.id, User.role == "college_admin").all()
        st_count = db.query(User).filter(User.college_id == c.id, User.role == "student").count()
        bank_count = db.query(CollegeQuestionBank).filter(CollegeQuestionBank.college_id == c.id).count()
        out.append({
            "id": c.id,
            "name": c.name,
            "code": c.code,
            "city": c.city,
            "tier": c.tier,
            "is_active": bool(c.is_active),
            "students_count": st_count,
            "banks_count": bank_count,
            "admins": [{"id": a.id, "username": a.username, "email": a.email, "is_active": bool(a.is_active)} for a in c_admins],
            "created_at": c.created_at.isoformat() if c.created_at else "",
        })
    return {"colleges": out}


@app.post("/api/admin/colleges")
def admin_create_college(req: CollegeCreateReq, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    code = req.code.strip().upper()
    name = req.name.strip()
    admin_username = req.admin_username.strip()
    admin_email = req.admin_email.strip().lower()

    if not name or not code:
        raise HTTPException(status_code=400, detail="College name and code are required")
    if len(admin_username) < 2 or "@" not in admin_email or len(req.admin_password) < 6:
        raise HTTPException(status_code=400, detail="Valid college admin username, email, and password (6+ chars) are required")
    if db.query(College).filter(func.upper(College.code) == code).first():
        raise HTTPException(status_code=400, detail="College code already exists")
    if db.query(User).filter((func.lower(User.email) == admin_email) | (func.lower(User.username) == admin_username.lower())).first():
        raise HTTPException(status_code=400, detail="College admin username or email is already registered")

    col = College(
        name=name,
        code=code,
        city=req.city.strip(),
        tier=req.tier if req.tier in ("free", "plus", "pro") else "plus",
        is_active=True,
    )
    db.add(col)
    db.flush()

    c_admin = User(
        username=admin_username,
        email=admin_email,
        password_hash=hash_password(req.admin_password),
        role="college_admin",
        tier="pro",
        college_id=col.id,
        is_active=True,
    )
    db.add(c_admin)
    db.commit()
    db.refresh(col)
    return {"status": "created", "college_id": col.id, "code": col.code}


@app.patch("/api/admin/colleges/{college_id}")
def admin_update_college(college_id: int, req: CollegeUpdateReq, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    col = db.query(College).filter(College.id == college_id).first()
    if not col:
        raise HTTPException(status_code=404, detail="College not found")
    if req.name is not None:
        col.name = req.name.strip()
    if req.city is not None:
        col.city = req.city.strip()
    if req.tier is not None and req.tier in ("free", "plus", "pro"):
        col.tier = req.tier
    if req.is_active is not None:
        col.is_active = bool(req.is_active)
    db.commit()
    return {"status": "updated", "id": col.id, "is_active": col.is_active}


@app.delete("/api/admin/colleges/{college_id}")
def admin_delete_college(college_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    col = db.query(College).filter(College.id == college_id).first()
    if not col:
        raise HTTPException(status_code=404, detail="College not found")
    # Clean up attendance, courses, question banks, and college admins cleanly for PostgreSQL FKs
    sess_ids = [r[0] for r in db.query(AttendanceSession.id).filter(AttendanceSession.college_id == college_id).all()]
    if sess_ids:
        db.query(AttendanceRecord).filter(AttendanceRecord.session_id.in_(sess_ids)).delete(synchronize_session=False)
        db.query(AttendanceSession).filter(AttendanceSession.id.in_(sess_ids)).delete(synchronize_session=False)
    crs_ids = [r[0] for r in db.query(CollegeCourse.id).filter(CollegeCourse.college_id == college_id).all()]
    if crs_ids:
        day_ids = [r[0] for r in db.query(CourseDay.id).filter(CourseDay.course_id.in_(crs_ids)).all()]
        if day_ids:
            db.query(DayFeedback).filter(DayFeedback.day_id.in_(day_ids)).delete(synchronize_session=False)
            db.query(CourseDay).filter(CourseDay.id.in_(day_ids)).delete(synchronize_session=False)
        db.query(CourseModule).filter(CourseModule.course_id.in_(crs_ids)).delete(synchronize_session=False)
        db.query(CollegeCourse).filter(CollegeCourse.id.in_(crs_ids)).delete(synchronize_session=False)
    bank_ids = [r[0] for r in db.query(CollegeQuestionBank.id).filter(CollegeQuestionBank.college_id == college_id).all()]
    if bank_ids:
        db.query(CollegeQuestionBankEntry).filter(CollegeQuestionBankEntry.bank_id.in_(bank_ids)).delete(synchronize_session=False)
        db.query(CollegeQuestionBank).filter(CollegeQuestionBank.id.in_(bank_ids)).delete(synchronize_session=False)
    db.query(QuestionBankItem).filter(QuestionBankItem.college_id == college_id).update({"college_id": None}, synchronize_session=False)
    c_admin_ids = [r[0] for r in db.query(User.id).filter(User.college_id == college_id, User.role == "college_admin").all()]
    for aid in c_admin_ids:
        _cleanup_user_references(db, aid)
    if c_admin_ids:
        db.query(User).filter(User.id.in_(c_admin_ids)).delete(synchronize_session=False)
    db.query(User).filter(User.college_id == college_id, User.role == "student").update({"college_id": None}, synchronize_session=False)
    db.delete(col)
    db.commit()
    return {"status": "deleted", "id": college_id}


@app.get("/api/admin/students")
def admin_list_students(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    college_names = {c.id: c.name for c in db.query(College.id, College.name).all()}
    users = db.query(User).filter(User.role.in_(["student", "college_admin"])).order_by(User.created_at.desc()).all()
    out = []
    for s in users:
        out.append({
            "id": s.id,
            "username": s.username,
            "email": s.email,
            "role": s.role,
            "tier": s.tier,
            "college_id": s.college_id,
            "college_name": college_names.get(s.college_id, "") if s.college_id else "",
            "roll_no": s.roll_no or "",
            "is_active": bool(s.is_active),
            "xp": s.xp,
            "solved": len(_user_solved_task_ids(db, s.id)),
            "created_at": s.created_at.isoformat() if s.created_at else "",
        })
    return {"students": out}


@app.patch("/api/admin/students/{user_id}/tier")
def admin_update_student_tier(user_id: int, req: TierUpdateReq, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if req.tier not in ("free", "plus", "pro"):
        raise HTTPException(status_code=400, detail="Tier must be free, plus, or pro")
    student = db.query(User).filter(User.id == user_id, User.role != "admin").first()
    if not student:
        raise HTTPException(status_code=404, detail="User not found")
    student.tier = req.tier
    db.commit()
    return {"status": "updated", "id": student.id, "tier": student.tier}


@app.patch("/api/admin/users/{user_id}/access")
def admin_update_user_access(user_id: int, req: UserAccessUpdateReq, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    target = db.query(User).filter(User.id == user_id, User.role != "admin").first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if req.tier is not None and req.tier in ("free", "plus", "pro"):
        target.tier = req.tier
    if req.is_active is not None:
        target.is_active = bool(req.is_active)
    if req.role is not None and req.role in ("student", "college_admin"):
        target.role = req.role
    if req.college_id is not None:
        target.college_id = None if req.college_id == 0 else req.college_id
    if req.roll_no is not None:
        target.roll_no = req.roll_no.strip()
    db.commit()
    return {"status": "updated", "user": _serialize_user(db, target)}


@app.delete("/api/admin/students/{user_id}")
def admin_delete_student(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    student = db.query(User).filter(User.id == user_id, User.role != "admin").first()
    if not student:
        raise HTTPException(status_code=404, detail="User not found")
    _cleanup_user_references(db, student.id)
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


# =========================================================================
# EXTERNAL CODING PROFILES (LEETCODE, CODECHEF, CODEFORCES, GFG) & SYNC
# =========================================================================
class ExternalProfilesReq(BaseModel):
    leetcode: str = ""
    codechef: str = ""
    codeforces: str = ""
    gfg: str = ""


class ExternalSolvedToggleReq(BaseModel):
    platform: str
    problem_key: str
    solved: bool = True


def _normalize_problem_key(platform: str, raw: str) -> str:
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if "leetcode.com/problems/" in s:
        part = s.split("leetcode.com/problems/", 1)[1].split("/")[0].split("?")[0]
        return part.strip()
    if "codeforces.com/" in s:
        m = re.search(r"(?:contest|problemset/problem)/(\d+)/(?:problem/)?([a-z0-9]+)", s)
        if m:
            return f"{m.group(1)}{m.group(2)}"
    if "codechef.com/problems/" in s:
        return s.split("codechef.com/problems/", 1)[1].split("/")[0].split("?")[0].strip()
    if "geeksforgeeks.org/problems/" in s:
        return s.split("geeksforgeeks.org/problems/", 1)[1].split("/")[0].split("?")[0].strip()
    return s.strip("/")


@app.put("/api/profile/external-links")
def update_external_links(req: ExternalProfilesReq, user: User = Depends(require_user), db: Session = Depends(get_db)):
    user.leetcode_handle = req.leetcode.strip().lstrip("@")
    user.codechef_handle = req.codechef.strip().lstrip("@")
    user.codeforces_handle = req.codeforces.strip().lstrip("@")
    user.gfg_handle = req.gfg.strip().lstrip("@")
    db.commit()
    db.refresh(user)
    return {"status": "updated", "user": _serialize_user(db, user)}


@app.post("/api/profile/external-links/sync")
def sync_external_profiles(user: User = Depends(require_user), db: Session = Depends(get_db)):
    synced = {"leetcode": 0, "codeforces": 0, "codechef": 0, "gfg": 0}
    notes: list[str] = []

    def _upsert(platform: str, key: str):
        k = _normalize_problem_key(platform, key)
        if not k:
            return False
        exists = db.query(ExternalSolvedProblem).filter(
            ExternalSolvedProblem.user_id == user.id,
            ExternalSolvedProblem.platform == platform,
            ExternalSolvedProblem.problem_key == k,
        ).first()
        if not exists:
            db.add(ExternalSolvedProblem(user_id=user.id, platform=platform, problem_key=k, verified_via="sync"))
            return True
        return False

    # 1. Codeforces Official Public API
    if user.codeforces_handle:
        try:
            url = f"https://codeforces.com/api/user.status?handle={urllib.request.quote(user.codeforces_handle)}&from=1&count=300"
            req_cf = urllib.request.Request(url, headers={"User-Agent": "PaperCode-LMS/1.0"})
            with urllib.request.urlopen(req_cf, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                if data.get("status") == "OK":
                    for sub in data.get("result", []):
                        if sub.get("verdict") == "OK":
                            prob = sub.get("problem") or {}
                            cid = prob.get("contestId")
                            idx = prob.get("index")
                            if cid and idx:
                                if _upsert("codeforces", f"{cid}{idx}"):
                                    synced["codeforces"] += 1
                else:
                    notes.append("Codeforces API returned non-OK status")
        except Exception as exc:
            notes.append(f"Codeforces sync skipped: {type(exc).__name__}")

    # 2. LeetCode Public GraphQL recentAcSubmissionList
    if user.leetcode_handle:
        try:
            gql_payload = json.dumps({
                "query": "query recentAcSubmissions($username: String!, $limit: Int!) { recentAcSubmissionList(username: $username, limit: $limit) { titleSlug } }",
                "variables": {"username": user.leetcode_handle, "limit": 100},
            }).encode("utf-8")
            req_lc = urllib.request.Request(
                "https://leetcode.com/graphql",
                data=gql_payload,
                headers={"Content-Type": "application/json", "User-Agent": "PaperCode-LMS/1.0"},
                method="POST",
            )
            with urllib.request.urlopen(req_lc, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                items = (data.get("data") or {}).get("recentAcSubmissionList") or []
                for it in items:
                    slug = it.get("titleSlug") or ""
                    if slug and _upsert("leetcode", slug):
                        synced["leetcode"] += 1
        except Exception as exc:
            notes.append(f"LeetCode sync skipped: {type(exc).__name__}")

    if user.codechef_handle:
        notes.append("CodeChef handle linked (use Verify/Mark Solved on practice items if public feed is restricted)")
    if user.gfg_handle:
        notes.append("GFG handle linked (use Verify/Mark Solved on practice items if public feed is restricted)")

    db.commit()
    db.refresh(user)
    return {"status": "synced", "synced": synced, "notes": notes, "user": _serialize_user(db, user)}


@app.post("/api/profile/external-solved/toggle")
def toggle_external_solved(req: ExternalSolvedToggleReq, user: User = Depends(require_user), db: Session = Depends(get_db)):
    platform = (req.platform or "").strip().lower()
    if platform not in ("leetcode", "codechef", "codeforces", "gfg"):
        raise HTTPException(status_code=400, detail="Platform must be leetcode, codechef, codeforces, or gfg")
    key = _normalize_problem_key(platform, req.problem_key)
    if not key:
        raise HTTPException(status_code=400, detail="Valid problem key/slug is required")
    existing = db.query(ExternalSolvedProblem).filter(
        ExternalSolvedProblem.user_id == user.id,
        ExternalSolvedProblem.platform == platform,
        ExternalSolvedProblem.problem_key == key,
    ).first()
    if req.solved:
        if not existing:
            db.add(ExternalSolvedProblem(user_id=user.id, platform=platform, problem_key=key, verified_via="manual"))
    else:
        if existing:
            db.delete(existing)
    db.commit()
    db.refresh(user)
    return {"status": "updated", "user": _serialize_user(db, user)}


# =========================================================================
# COLLEGE LMS: COURSES, DAYS, LEARNING RESOURCES, ASSIGNMENTS & FEEDBACK
# =========================================================================
class CourseCreateReq(BaseModel):
    title: str
    batch_code: str = ""
    description: str = ""
    college_id: int | None = None


class CourseModuleReq(BaseModel):
    title: str
    duration_label: str = ""
    order_index: int = 1


class CourseDayUpsertReq(BaseModel):
    module_id: int | None = None
    day_number: int = 1
    title: str
    session_date: str = ""
    status: str = "Scheduled"
    class_topics: str | list = ""
    self_learning: str | list = ""
    notes: str | list = ""
    coding_assignments: list[dict] = []
    mcq_assignments: list[dict] = []
    practice_assignments: list[dict] = []
    external_assignments: list[dict] = []


class CodingAssignmentRunReq(BaseModel):
    code: str
    mode: str = "public"  # public | submit


class DayFeedbackReq(BaseModel):
    rating: int = 5
    comment: str = ""


def _safe_json_list(raw: str) -> list:
    try:
        v = json.loads(raw or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _parse_resource_items(raw: str) -> list[dict]:
    s = (raw or "").strip()
    if not s:
        return []
    try:
        v = json.loads(s)
        if isinstance(v, list):
            out = []
            for idx, it in enumerate(v):
                if isinstance(it, dict):
                    out.append({"id": it.get("id") or f"item_{idx+1}", "title": str(it.get("title") or "").strip(), "detail": str(it.get("detail") or "").strip(), "url": str(it.get("url") or "").strip()})
                elif str(it).strip():
                    out.append({"id": f"item_{idx+1}", "title": str(it).strip(), "detail": "", "url": ""})
            return [x for x in out if x["title"] or x["detail"] or x["url"]]
    except Exception:
        pass
    return [{"id": f"item_{i+1}", "title": line.strip(), "detail": "", "url": ""} for i, line in enumerate(s.splitlines()) if line.strip()]


def _encode_resource_field(val) -> str:
    if isinstance(val, list):
        return json.dumps(val)
    return str(val or "").strip()


def _serialize_course(db: Session, course: CollegeCourse, viewer: User) -> dict:
    user_ext = set()
    if viewer:
        for r in db.query(ExternalSolvedProblem).filter(ExternalSolvedProblem.user_id == viewer.id).all():
            user_ext.add((r.platform.lower(), r.problem_key.lower()))
    user_map = {u.id: u.username for u in db.query(User.id, User.username).filter(User.college_id == course.college_id).all()}

    days_out = []
    for d in course.days:
        fbs = db.query(DayFeedback).filter(DayFeedback.day_id == d.id).order_by(DayFeedback.created_at.desc()).all()
        avg_rating = round(sum(f.rating for f in fbs) / len(fbs), 1) if fbs else 0.0
        my_fb = next((f for f in fbs if viewer and f.user_id == viewer.id), None)
        practice_list = _safe_json_list(d.practice_assignments_json)
        enriched_practice = []
        for p in practice_list:
            plat = str(p.get("platform") or "leetcode").lower()
            pkey = _normalize_problem_key(plat, str(p.get("slug") or p.get("url") or p.get("title") or ""))
            enriched_practice.append({
                "title": p.get("title") or pkey,
                "platform": plat,
                "slug": pkey,
                "url": p.get("url") or "",
                "solved": (plat, pkey) in user_ext,
            })

        is_staff = bool(viewer and viewer.role in ("admin", "college_admin"))
        raw_coding = _safe_json_list(d.coding_assignments_json)
        safe_coding = []
        for idx, ca in enumerate(raw_coding):
            if not isinstance(ca, dict):
                ca = {"title": str(ca)}
            pub_t = str(ca.get("public_tests") or "")
            hid_t = str(ca.get("hidden_tests") or "")
            entry = {
                "id": str(ca.get("id") or f"ca_{idx+1}"),
                "title": str(ca.get("title") or f"Coding Problem {idx+1}"),
                "difficulty": str(ca.get("difficulty") or "Medium"),
                "prompt": str(ca.get("prompt") or ""),
                "starter_code": str(ca.get("starter_code") or "def solve():\n    pass\n"),
                "public_tests": pub_t,
                "hidden_tests_count": len([ln for ln in hid_t.splitlines() if ln.strip() and not ln.strip().startswith("#")]),
            }
            if is_staff:
                entry["hidden_tests"] = hid_t
                entry["solution_code"] = str(ca.get("solution_code") or "")
            safe_coding.append(entry)

        days_out.append({
            "id": d.id,
            "course_id": d.course_id,
            "module_id": d.module_id,
            "day_number": d.day_number,
            "title": d.title,
            "session_date": d.session_date,
            "status": d.status,
            "class_topics": d.class_topics,
            "self_learning": d.self_learning,
            "notes": d.notes,
            "class_topics_list": _parse_resource_items(d.class_topics),
            "self_learning_list": _parse_resource_items(d.self_learning),
            "notes_list": _parse_resource_items(d.notes),
            "coding_assignments": safe_coding,
            "mcq_assignments": _safe_json_list(d.mcq_assignments_json),
            "practice_assignments": enriched_practice,
            "external_assignments": _safe_json_list(d.external_assignments_json),
            "feedback_count": len(fbs),
            "avg_rating": avg_rating,
            "my_feedback": {"rating": my_fb.rating, "comment": my_fb.comment} if my_fb else None,
            "feedbacks": [
                {
                    "id": f.id,
                    "username": user_map.get(f.user_id, f"User #{f.user_id}"),
                    "rating": f.rating,
                    "comment": f.comment,
                    "created_at": f.created_at.isoformat() if f.created_at else "",
                }
                for f in fbs[:30]
            ] if viewer and viewer.role in ("admin", "college_admin") else [],
        })

    return {
        "id": course.id,
        "college_id": course.college_id,
        "title": course.title,
        "batch_code": course.batch_code,
        "description": course.description,
        "is_active": bool(course.is_active),
        "created_at": course.created_at.isoformat() if course.created_at else "",
        "modules": [
            {
                "id": mod.id,
                "course_id": mod.course_id,
                "title": mod.title,
                "duration_label": mod.duration_label,
                "order_index": mod.order_index,
                "days": [d for d in days_out if d.get("module_id") == mod.id],
            }
            for mod in course.modules
        ],
        "days": days_out,
    }


@app.get("/api/college/courses")
def list_college_courses(college_id: int | None = Query(default=None), user: User = Depends(require_user), db: Session = Depends(get_db)):
    if user.role == "student":
        if not user.college_id:
            return {"courses": []}
        target_cid = user.college_id
    else:
        target_cid = _resolve_target_college_id(user, college_id)
    courses = db.query(CollegeCourse).filter(CollegeCourse.college_id == target_cid).order_by(CollegeCourse.created_at.desc()).all()
    return {"courses": [_serialize_course(db, c, user) for c in courses], "college_id": target_cid}


@app.post("/api/college/courses")
def create_college_course(req: CourseCreateReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    target_cid = _resolve_target_college_id(user, req.college_id)
    if not req.title.strip():
        raise HTTPException(status_code=400, detail="Course title is required")
    course = CollegeCourse(
        college_id=target_cid,
        title=req.title.strip(),
        batch_code=req.batch_code.strip(),
        description=req.description.strip(),
        is_active=True,
        created_by_id=user.id,
    )
    db.add(course)
    db.commit()
    db.refresh(course)
    return {"status": "created", "course": _serialize_course(db, course, user)}


@app.delete("/api/college/courses/{course_id}")
def delete_college_course(course_id: int, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    course = db.query(CollegeCourse).filter(CollegeCourse.id == course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    if user.role == "college_admin" and course.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot delete another college's course")
    sess_ids = [r[0] for r in db.query(AttendanceSession.id).filter(AttendanceSession.course_id == course_id).all()]
    if sess_ids:
        db.query(AttendanceRecord).filter(AttendanceRecord.session_id.in_(sess_ids)).delete(synchronize_session=False)
        db.query(AttendanceSession).filter(AttendanceSession.id.in_(sess_ids)).delete(synchronize_session=False)
    db.delete(course)
    db.commit()
    return {"status": "deleted", "id": course_id}


@app.post("/api/college/courses/{course_id}/days")
def create_course_day(course_id: int, req: CourseDayUpsertReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    course = db.query(CollegeCourse).filter(CollegeCourse.id == course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    if user.role == "college_admin" and course.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot modify another college's course")
    if not req.title.strip():
        raise HTTPException(status_code=400, detail="Day title is required")
    day = CourseDay(
        course_id=course.id,
        module_id=req.module_id,
        day_number=max(1, int(req.day_number or (len(course.days) + 1))),
        title=req.title.strip(),
        session_date=req.session_date.strip(),
        status=req.status if req.status in ("Scheduled", "Completed") else "Scheduled",
        class_topics=_encode_resource_field(req.class_topics),
        self_learning=_encode_resource_field(req.self_learning),
        notes=_encode_resource_field(req.notes),
        coding_assignments_json=json.dumps(req.coding_assignments or []),
        mcq_assignments_json=json.dumps(req.mcq_assignments or []),
        practice_assignments_json=json.dumps(req.practice_assignments or []),
        external_assignments_json=json.dumps(req.external_assignments or []),
    )
    db.add(day)
    db.commit()
    db.refresh(day)
    db.refresh(course)
    return {"status": "created", "day_id": day.id, "course": _serialize_course(db, course, user)}


@app.put("/api/college/days/{day_id}")
def update_course_day(day_id: int, req: CourseDayUpsertReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    day = db.query(CourseDay).filter(CourseDay.id == day_id).first()
    if not day:
        raise HTTPException(status_code=404, detail="Course day not found")
    course = db.query(CollegeCourse).filter(CollegeCourse.id == day.course_id).first()
    if user.role == "college_admin" and course and course.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot modify another college's day")
    day.day_number = max(1, int(req.day_number or day.day_number))
    day.title = req.title.strip() or day.title
    day.session_date = req.session_date.strip()
    day.status = req.status if req.status in ("Scheduled", "Completed") else day.status
    day.module_id = req.module_id if req.module_id is not None else day.module_id
    day.class_topics = _encode_resource_field(req.class_topics)
    day.self_learning = _encode_resource_field(req.self_learning)
    day.notes = _encode_resource_field(req.notes)
    day.coding_assignments_json = json.dumps(req.coding_assignments or [])
    day.mcq_assignments_json = json.dumps(req.mcq_assignments or [])
    day.practice_assignments_json = json.dumps(req.practice_assignments or [])
    day.external_assignments_json = json.dumps(req.external_assignments or [])
    db.commit()
    db.refresh(course)
    return {"status": "updated", "course": _serialize_course(db, course, user)}


@app.delete("/api/college/days/{day_id}")
def delete_course_day(day_id: int, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    day = db.query(CourseDay).filter(CourseDay.id == day_id).first()
    if not day:
        raise HTTPException(status_code=404, detail="Course day not found")
    course = db.query(CollegeCourse).filter(CollegeCourse.id == day.course_id).first()
    if user.role == "college_admin" and course and course.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot delete another college's day")
    db.delete(day)
    db.commit()
    return {"status": "deleted", "id": day_id}


@app.post("/api/college/days/{day_id}/feedback")
def submit_day_feedback(day_id: int, req: DayFeedbackReq, user: User = Depends(require_user), db: Session = Depends(get_db)):
    day = db.query(CourseDay).filter(CourseDay.id == day_id).first()
    if not day:
        raise HTTPException(status_code=404, detail="Course day not found")
    course = db.query(CollegeCourse).filter(CollegeCourse.id == day.course_id).first()
    if user.role == "student" and course and user.college_id != course.college_id:
        raise HTTPException(status_code=403, detail="You are not enrolled in this college's course")
    rating = min(5, max(1, int(req.rating or 5)))
    existing = db.query(DayFeedback).filter(DayFeedback.day_id == day_id, DayFeedback.user_id == user.id).first()
    if existing:
        existing.rating = rating
        existing.comment = req.comment.strip()
    else:
        db.add(DayFeedback(day_id=day_id, user_id=user.id, rating=rating, comment=req.comment.strip()))
    db.commit()
    return {"status": "saved", "rating": rating, "comment": req.comment.strip()}


# =========================================================================
# CODE-BASED STUDENT ATTENDANCE (ALGOTUTOR-STYLE KPIs + LIVE CHECK-IN)
# =========================================================================
class AttendanceSessionCreateReq(BaseModel):
    course_id: int
    day_id: int | None = None
    title: str
    session_date: str = ""
    college_id: int | None = None


class AttendanceSessionPatchReq(BaseModel):
    is_open: bool | None = None
    regenerate_code: bool = False


class ManualAttendanceReq(BaseModel):
    user_id: int
    status: str = "present"  # present | absent


class AttendanceCheckInReq(BaseModel):
    code: str


def _generate_attendance_code(db: Session) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(20):
        code = "PC-" + "".join(secrets.choice(alphabet) for _ in range(5))
        if not db.query(AttendanceSession).filter(AttendanceSession.code == code).first():
            return code
    return "PC-" + secrets.token_hex(3).upper()


@app.get("/api/college/attendance")
def get_college_attendance(
    college_id: int | None = Query(default=None),
    course_id: int | None = Query(default=None),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    user: User = Depends(require_college_admin),
    db: Session = Depends(get_db),
):
    target_cid = _resolve_target_college_id(user, college_id)
    students = db.query(User).filter(User.role == "student", User.college_id == target_cid).order_by(User.username.asc()).all()
    total_students = len(students)

    q = db.query(AttendanceSession).filter(AttendanceSession.college_id == target_cid)
    if course_id:
        q = q.filter(AttendanceSession.course_id == course_id)
    all_sessions = q.order_by(AttendanceSession.session_date.desc(), AttendanceSession.created_at.desc()).all()

    filtered = []
    for s in all_sessions:
        sd = (s.session_date or "").strip()
        if date_from and sd and sd < date_from:
            continue
        if date_to and sd and sd > date_to:
            continue
        filtered.append(s)

    course_map = {c.id: c.title for c in db.query(CollegeCourse).filter(CollegeCourse.college_id == target_cid).all()}
    total_present_records = 0
    total_possible_records = 0
    sessions_out = []

    for s in filtered:
        recs = db.query(AttendanceRecord).filter(AttendanceRecord.session_id == s.id).all()
        rec_map = {r.user_id: r for r in recs}
        present_cnt = sum(1 for st in students if rec_map.get(st.id) and rec_map[st.id].status == "present")
        absent_cnt = max(0, total_students - present_cnt)
        total_present_records += present_cnt
        total_possible_records += total_students

        roster = []
        for st in students:
            r = rec_map.get(st.id)
            roster.append({
                "user_id": st.id,
                "username": st.username,
                "email": st.email,
                "roll_no": st.roll_no or "",
                "status": r.status if r else "absent",
                "marked_via": r.marked_via if r else "",
                "marked_at": r.marked_at.isoformat() if (r and r.marked_at) else "",
            })

        sessions_out.append({
            "id": s.id,
            "course_id": s.course_id,
            "course_title": course_map.get(s.course_id, ""),
            "day_id": s.day_id,
            "title": s.title,
            "session_date": s.session_date,
            "code": s.code,
            "is_open": bool(s.is_open),
            "present_count": present_cnt,
            "absent_count": absent_cnt,
            "unmarked_flag": bool((not s.is_open) and total_students > 0 and present_cnt == 0),
            "roster": roster,
        })

    absent_total = max(0, total_possible_records - total_present_records)
    att_rate = round((total_present_records / total_possible_records) * 100, 1) if total_possible_records > 0 else 0.0

    return {
        "college_id": target_cid,
        "kpis": {
            "total_students": total_students,
            "present_count": total_present_records,
            "absent_count": absent_total,
            "attendance_rate": att_rate,
            "sessions_covered": len(sessions_out),
        },
        "sessions": sessions_out,
    }


@app.post("/api/college/attendance/sessions")
def create_attendance_session(req: AttendanceSessionCreateReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    target_cid = _resolve_target_college_id(user, req.college_id)
    course = db.query(CollegeCourse).filter(CollegeCourse.id == req.course_id, CollegeCourse.college_id == target_cid).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found in this college")
    if not req.title.strip():
        raise HTTPException(status_code=400, detail="Session title is required")
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sess = AttendanceSession(
        college_id=target_cid,
        course_id=course.id,
        day_id=req.day_id,
        title=req.title.strip(),
        session_date=req.session_date.strip() or today_str,
        code=_generate_attendance_code(db),
        is_open=True,
        created_by_id=user.id,
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return {
        "status": "created",
        "session": {
            "id": sess.id,
            "course_id": sess.course_id,
            "day_id": sess.day_id,
            "title": sess.title,
            "session_date": sess.session_date,
            "code": sess.code,
            "is_open": bool(sess.is_open),
        },
    }


@app.patch("/api/college/attendance/sessions/{session_id}")
def patch_attendance_session(session_id: int, req: AttendanceSessionPatchReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    sess = db.query(AttendanceSession).filter(AttendanceSession.id == session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Attendance session not found")
    if user.role == "college_admin" and sess.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot modify another college's attendance session")
    if req.is_open is not None:
        sess.is_open = bool(req.is_open)
    if req.regenerate_code:
        sess.code = _generate_attendance_code(db)
    db.commit()
    db.refresh(sess)
    return {"status": "updated", "id": sess.id, "code": sess.code, "is_open": bool(sess.is_open)}


@app.post("/api/college/attendance/sessions/{session_id}/manual")
def manual_mark_attendance(session_id: int, req: ManualAttendanceReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    sess = db.query(AttendanceSession).filter(AttendanceSession.id == session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Attendance session not found")
    if user.role == "college_admin" and sess.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot modify another college's attendance")
    status_val = "present" if req.status == "present" else "absent"
    rec = db.query(AttendanceRecord).filter(AttendanceRecord.session_id == session_id, AttendanceRecord.user_id == req.user_id).first()
    if rec:
        rec.status = status_val
        rec.marked_via = "manual"
    else:
        db.add(AttendanceRecord(session_id=session_id, user_id=req.user_id, status=status_val, marked_via="manual"))
    db.commit()
    return {"status": "updated", "session_id": session_id, "user_id": req.user_id, "attendance_status": status_val}


@app.post("/api/student/attendance/checkin")
def student_attendance_checkin(req: AttendanceCheckInReq, user: User = Depends(require_user), db: Session = Depends(get_db)):
    code = (req.code or "").strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="Please enter an attendance code")
    sess = db.query(AttendanceSession).filter(func.upper(AttendanceSession.code) == code).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Invalid attendance code. Please check with your faculty.")
    if not sess.is_open:
        raise HTTPException(status_code=400, detail="This attendance code is closed. Contact your faculty.")
    if user.role == "student" and user.college_id and sess.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="This attendance code belongs to a different college")

    rec = db.query(AttendanceRecord).filter(AttendanceRecord.session_id == sess.id, AttendanceRecord.user_id == user.id).first()
    if rec:
        rec.status = "present"
        rec.marked_via = "code"
    else:
        db.add(AttendanceRecord(session_id=sess.id, user_id=user.id, status="present", marked_via="code"))
    db.commit()
    return {
        "status": "present",
        "session_id": sess.id,
        "title": sess.title,
        "session_date": sess.session_date,
        "message": f"Marked Present for {sess.title} ({sess.session_date})",
    }


@app.get("/api/student/attendance/history")
def student_attendance_history(user: User = Depends(require_user), db: Session = Depends(get_db)):
    if not user.college_id:
        return {"records": [], "present_count": 0, "total_sessions": 0, "attendance_rate": 0.0}
    sessions = db.query(AttendanceSession).filter(AttendanceSession.college_id == user.college_id).order_by(AttendanceSession.session_date.desc(), AttendanceSession.created_at.desc()).all()
    recs = {r.session_id: r for r in db.query(AttendanceRecord).filter(AttendanceRecord.user_id == user.id).all()}
    course_map = {c.id: c.title for c in db.query(CollegeCourse).filter(CollegeCourse.college_id == user.college_id).all()}
    out = []
    present_cnt = 0
    for s in sessions:
        r = recs.get(s.id)
        st = r.status if r else "absent"
        if st == "present":
            present_cnt += 1
        out.append({
            "session_id": s.id,
            "course_title": course_map.get(s.course_id, ""),
            "title": s.title,
            "session_date": s.session_date,
            "status": st,
            "marked_via": r.marked_via if r else "",
            "is_open": bool(s.is_open),
        })
    total = len(sessions)
    rate = round((present_cnt / total) * 100, 1) if total > 0 else 0.0
    return {"records": out, "present_count": present_cnt, "total_sessions": total, "attendance_rate": rate}


# =========================================================================
# COURSE MODULES & INTERACTIVE CODING ASSIGNMENT RUNNER (PUBLIC + HIDDEN)
# =========================================================================
@app.post("/api/college/courses/{course_id}/modules")
def create_course_module(course_id: int, req: CourseModuleReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    course = db.query(CollegeCourse).filter(CollegeCourse.id == course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    if user.role == "college_admin" and course.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot modify another college's course")
    if not req.title.strip():
        raise HTTPException(status_code=400, detail="Module title is required")
    mod = CourseModule(
        course_id=course.id,
        title=req.title.strip(),
        duration_label=req.duration_label.strip() or "15 Days",
        order_index=max(1, int(req.order_index or (len(course.modules) + 1))),
    )
    db.add(mod)
    db.commit()
    db.refresh(course)
    return {"status": "created", "module_id": mod.id, "course": _serialize_course(db, course, user)}


@app.put("/api/college/modules/{module_id}")
def update_course_module(module_id: int, req: CourseModuleReq, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    mod = db.query(CourseModule).filter(CourseModule.id == module_id).first()
    if not mod:
        raise HTTPException(status_code=404, detail="Module not found")
    course = db.query(CollegeCourse).filter(CollegeCourse.id == mod.course_id).first()
    if user.role == "college_admin" and course and course.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot modify another college's module")
    mod.title = req.title.strip() or mod.title
    mod.duration_label = req.duration_label.strip() or mod.duration_label
    mod.order_index = max(1, int(req.order_index or mod.order_index))
    db.commit()
    db.refresh(course)
    return {"status": "updated", "course": _serialize_course(db, course, user)}


@app.delete("/api/college/modules/{module_id}")
def delete_course_module(module_id: int, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    mod = db.query(CourseModule).filter(CourseModule.id == module_id).first()
    if not mod:
        raise HTTPException(status_code=404, detail="Module not found")
    course = db.query(CollegeCourse).filter(CollegeCourse.id == mod.course_id).first()
    if user.role == "college_admin" and course and course.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="Cannot delete another college's module")
    db.query(CourseDay).filter(CourseDay.module_id == module_id).update({"module_id": None})
    db.delete(mod)
    db.commit()
    return {"status": "deleted", "id": module_id}


@app.post("/api/college/days/{day_id}/coding/{assignment_id}/run")
def run_day_coding_assignment(day_id: int, assignment_id: str, req: CodingAssignmentRunReq, user: User = Depends(require_user), db: Session = Depends(get_db)):
    day = db.query(CourseDay).filter(CourseDay.id == day_id).first()
    if not day:
        raise HTTPException(status_code=404, detail="Chapter / Day not found")
    course = db.query(CollegeCourse).filter(CollegeCourse.id == day.course_id).first()
    if user.role == "student" and course and user.college_id != course.college_id:
        raise HTTPException(status_code=403, detail="Not enrolled in this college's course")

    coding_list = _safe_json_list(day.coding_assignments_json)
    target = None
    for idx, ca in enumerate(coding_list):
        cid = str(ca.get("id") or f"ca_{idx+1}")
        if cid == assignment_id:
            target = ca
            break
    if not target:
        raise HTTPException(status_code=404, detail="Coding assignment not found")

    pub_tests = str(target.get("public_tests") or "").strip()
    hid_tests = str(target.get("hidden_tests") or "").strip()

    pub_res = execute_submission(req.code, pub_tests or "assert True")
    pub_ok = bool(pub_res["passed"])
    pub_out = str(pub_res["output"])
    pub_ms = int(pub_res["runtime_ms"])
    if req.mode != "submit" or not hid_tests:
        return {
            "mode": req.mode,
            "passed": pub_ok,
            "public_passed": pub_ok,
            "hidden_passed": None if req.mode != "submit" else True,
            "runtime_ms": pub_ms,
            "output": pub_out,
        }

    hid_res = execute_submission(req.code, hid_tests)
    hid_ok = bool(hid_res["passed"])
    hid_ms = int(hid_res["runtime_ms"])
    overall = pub_ok and hid_ok
    safe_summary = (
        f"Public Test Cases: {'PASSED' if pub_ok else 'FAILED'}\n{pub_out}\n\n"
        f"Hidden Test Cases: {'ALL PASSED' if hid_ok else 'FAILED (one or more hidden edge cases did not pass)'}"
    )
    return {
        "mode": "submit",
        "passed": overall,
        "public_passed": pub_ok,
        "hidden_passed": hid_ok,
        "runtime_ms": pub_ms + hid_ms,
        "output": safe_summary,
    }
