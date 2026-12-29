import csv, io, json, os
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
    QuestionBankItem, CollegeQuestionBank, CollegeQuestionBankEntry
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


@app.delete("/api/college/students/{user_id}")
def college_delete_student(user_id: int, user: User = Depends(require_college_admin), db: Session = Depends(get_db)):
    student = db.query(User).filter(User.id == user_id, User.role == "student").first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    if user.role == "college_admin" and student.college_id != user.college_id:
        raise HTTPException(status_code=403, detail="You can only delete students belonging to your college")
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
    # Remove college admins and unassign students from deleted college
    db.query(User).filter(User.college_id == college_id, User.role == "college_admin").delete()
    db.query(User).filter(User.college_id == college_id, User.role == "student").update({"college_id": None})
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
