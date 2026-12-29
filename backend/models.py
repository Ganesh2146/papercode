from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.orm import relationship
from .database import Base


def utcnow():
    return datetime.now(timezone.utc)


class College(Base):
    __tablename__ = "colleges"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(180), nullable=False)
    code = Column(String(64), unique=True, index=True, nullable=False)
    city = Column(String(120), default="", nullable=False)
    tier = Column(String(16), default="plus", nullable=False)  # free | plus | pro
    is_active = Column(Boolean, default=True, nullable=False)
    approved_papers_json = Column(Text, default="[]", nullable=False)
    approved_roadmaps_json = Column(Text, default="[]", nullable=False)
    approved_features_json = Column(Text, default='{"interview":true,"jobs":true,"leaderboard":true,"qbank":true}', nullable=False)
    created_at = Column(DateTime, default=utcnow)

    users = relationship("User", back_populates="college")
    question_banks = relationship("CollegeQuestionBank", back_populates="college", cascade="all, delete-orphan")


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, index=True, nullable=False)
    email = Column(String(120), unique=True, index=True, nullable=False)
    password_hash = Column(String(256), nullable=False)
    role = Column(String(24), default="student", nullable=False)  # student | college_admin | admin
    tier = Column(String(16), default="free", nullable=False)  # free | plus | pro
    college_id = Column(Integer, ForeignKey("colleges.id"), nullable=True, index=True)
    roll_no = Column(String(64), default="", nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    xp = Column(Integer, default=0, nullable=False)
    streak_days = Column(Integer, default=1, nullable=False)
    leetcode_handle = Column(String(80), default="", nullable=False)
    codechef_handle = Column(String(80), default="", nullable=False)
    codeforces_handle = Column(String(80), default="", nullable=False)
    gfg_handle = Column(String(80), default="", nullable=False)
    created_at = Column(DateTime, default=utcnow)

    college = relationship("College", back_populates="users")
    submissions = relationship("Submission", back_populates="user", cascade="all, delete-orphan")
    track_activities = relationship("TrackActivity", back_populates="user", cascade="all, delete-orphan")
    cold_mails = relationship("ColdMail", back_populates="user", cascade="all, delete-orphan")
    saved_jobs = relationship("SavedJob", back_populates="user", cascade="all, delete-orphan")


class Paper(Base):
    __tablename__ = "papers"
    id = Column(Integer, primary_key=True, index=True)
    slug = Column(String(64), unique=True, index=True, nullable=False)
    title = Column(String(200), nullable=False)
    authors = Column(String(160), nullable=False)
    year = Column(Integer, nullable=False)
    category = Column(String(64), nullable=False)
    track = Column(String(64), nullable=False)
    tier = Column(String(16), default="free", nullable=False)
    difficulty = Column(String(32), nullable=False)
    equation = Column(Text, nullable=False)
    abstract = Column(Text, nullable=False)

    problems = relationship("Problem", back_populates="paper", order_by="Problem.order_index", cascade="all, delete-orphan")


class Problem(Base):
    __tablename__ = "problems"
    id = Column(Integer, primary_key=True, index=True)
    paper_id = Column(Integer, ForeignKey("papers.id"), nullable=False)
    problem_id = Column(String(64), index=True, nullable=False)
    order_index = Column(Integer, default=1, nullable=False)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=False)
    expected_shape = Column(String(120), nullable=False)
    hint = Column(Text, nullable=False)
    starter_code = Column(Text, nullable=False)
    solution_code = Column(Text, nullable=False)
    unit_tests = Column(Text, nullable=False)

    paper = relationship("Paper", back_populates="problems")
    __table_args__ = (UniqueConstraint("paper_id", "problem_id", name="uq_paper_problem"),)


class QuestionBankItem(Base):
    __tablename__ = "question_bank_items"
    id = Column(Integer, primary_key=True, index=True)
    question_type = Column(String(16), default="mcq", nullable=False)  # mcq | coding
    title = Column(String(220), nullable=False)
    prompt = Column(Text, nullable=False)
    track = Column(String(64), default="Fundamentals", nullable=False)
    difficulty = Column(String(32), default="Medium", nullable=False)
    xp = Column(Integer, default=50, nullable=False)
    # MCQ fields
    options_json = Column(Text, default="[]", nullable=False)
    correct_option = Column(Integer, default=0, nullable=False)
    explanation = Column(Text, default="", nullable=False)
    # Coding fields
    expected_shape = Column(String(120), default="", nullable=False)
    hint = Column(Text, default="", nullable=False)
    starter_code = Column(Text, default="", nullable=False)
    solution_code = Column(Text, default="", nullable=False)
    unit_tests = Column(Text, default="", nullable=False)
    # Provenance
    source_type = Column(String(24), default="admin", nullable=False)  # admin | college
    college_id = Column(Integer, ForeignKey("colleges.id"), nullable=True, index=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)


class CollegeQuestionBank(Base):
    __tablename__ = "college_question_banks"
    id = Column(Integer, primary_key=True, index=True)
    college_id = Column(Integer, ForeignKey("colleges.id"), nullable=False, index=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, default="", nullable=False)
    is_published = Column(Boolean, default=True, nullable=False)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    college = relationship("College", back_populates="question_banks")
    entries = relationship("CollegeQuestionBankEntry", back_populates="bank", order_by="CollegeQuestionBankEntry.order_index", cascade="all, delete-orphan")


class CollegeQuestionBankEntry(Base):
    __tablename__ = "college_question_bank_entries"
    id = Column(Integer, primary_key=True, index=True)
    bank_id = Column(Integer, ForeignKey("college_question_banks.id"), nullable=False, index=True)
    entry_source = Column(String(24), nullable=False)  # paper_problem | bank_item
    paper_slug = Column(String(64), default="", nullable=False)
    problem_id = Column(String(64), default="", nullable=False)
    bank_item_id = Column(Integer, ForeignKey("question_bank_items.id"), nullable=True)
    order_index = Column(Integer, default=1, nullable=False)
    created_at = Column(DateTime, default=utcnow)

    bank = relationship("CollegeQuestionBank", back_populates="entries")


class Submission(Base):
    __tablename__ = "submissions"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    paper_slug = Column(String(64), index=True, nullable=False)
    problem_id = Column(String(64), index=True, nullable=False)
    code = Column(Text, nullable=False)
    passed = Column(Boolean, default=False, nullable=False)
    runtime_ms = Column(Integer, default=0, nullable=False)
    output = Column(Text, default="", nullable=False)
    created_at = Column(DateTime, default=utcnow)

    user = relationship("User", back_populates="submissions")


class TrackActivity(Base):
    __tablename__ = "track_activities"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    track_id = Column(String(64), index=True, nullable=False)
    paper_slug = Column(String(64), default="", nullable=False)
    problem_id = Column(String(64), default="", nullable=False)
    action = Column(String(24), default="visited", nullable=False)  # visited | solved
    created_at = Column(DateTime, default=utcnow)

    user = relationship("User", back_populates="track_activities")


class SavedJob(Base):
    __tablename__ = "saved_jobs"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    job_id = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=utcnow)
    user = relationship("User", back_populates="saved_jobs")
    __table_args__ = (UniqueConstraint("user_id", "job_id", name="uq_user_job"),)


class ColdMail(Base):
    __tablename__ = "cold_mails"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    target = Column(String(200), nullable=False)
    subject = Column(String(240), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow)

    user = relationship("User", back_populates="cold_mails")


class CollegeCourse(Base):
    __tablename__ = "college_courses"
    id = Column(Integer, primary_key=True, index=True)
    college_id = Column(Integer, ForeignKey("colleges.id"), nullable=False, index=True)
    title = Column(String(200), nullable=False)
    batch_code = Column(String(80), default="", nullable=False)
    description = Column(Text, default="", nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    modules = relationship("CourseModule", back_populates="course", order_by="CourseModule.order_index", cascade="all, delete-orphan")
    days = relationship("CourseDay", back_populates="course", order_by="CourseDay.day_number", cascade="all, delete-orphan")


class CourseModule(Base):
    __tablename__ = "course_modules"
    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("college_courses.id"), nullable=False, index=True)
    title = Column(String(220), nullable=False)
    duration_label = Column(String(64), default="", nullable=False)
    order_index = Column(Integer, default=1, nullable=False)
    created_at = Column(DateTime, default=utcnow)

    course = relationship("CollegeCourse", back_populates="modules")
    days = relationship("CourseDay", back_populates="module", order_by="CourseDay.day_number")


class CourseDay(Base):
    __tablename__ = "course_days"
    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("college_courses.id"), nullable=False, index=True)
    module_id = Column(Integer, ForeignKey("course_modules.id"), nullable=True, index=True)
    day_number = Column(Integer, default=1, nullable=False)
    title = Column(String(220), nullable=False)
    session_date = Column(String(32), default="", nullable=False)  # YYYY-MM-DD
    status = Column(String(24), default="Scheduled", nullable=False)  # Scheduled | Completed
    # Learning & Resources
    class_topics = Column(Text, default="", nullable=False)
    self_learning = Column(Text, default="", nullable=False)
    notes = Column(Text, default="", nullable=False)
    # Assignments (JSON lists)
    coding_assignments_json = Column(Text, default="[]", nullable=False)
    mcq_assignments_json = Column(Text, default="[]", nullable=False)
    practice_assignments_json = Column(Text, default="[]", nullable=False)  # [{title, platform, slug, url}]
    external_assignments_json = Column(Text, default="[]", nullable=False)  # [{title, url, notes}]
    created_at = Column(DateTime, default=utcnow)

    course = relationship("CollegeCourse", back_populates="days")
    module = relationship("CourseModule", back_populates="days")
    feedbacks = relationship("DayFeedback", back_populates="day", cascade="all, delete-orphan")
    attendance_sessions = relationship("AttendanceSession", back_populates="day", cascade="all, delete-orphan")


class DayFeedback(Base):
    __tablename__ = "day_feedbacks"
    id = Column(Integer, primary_key=True, index=True)
    day_id = Column(Integer, ForeignKey("course_days.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    rating = Column(Integer, default=5, nullable=False)  # 1..5
    comment = Column(Text, default="", nullable=False)
    created_at = Column(DateTime, default=utcnow)

    day = relationship("CourseDay", back_populates="feedbacks")
    __table_args__ = (UniqueConstraint("day_id", "user_id", name="uq_day_user_feedback"),)


class AttendanceSession(Base):
    __tablename__ = "attendance_sessions"
    id = Column(Integer, primary_key=True, index=True)
    college_id = Column(Integer, ForeignKey("colleges.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("college_courses.id"), nullable=False, index=True)
    day_id = Column(Integer, ForeignKey("course_days.id"), nullable=True, index=True)
    title = Column(String(220), nullable=False)
    session_date = Column(String(32), default="", nullable=False)  # YYYY-MM-DD
    code = Column(String(24), unique=True, index=True, nullable=False)
    is_open = Column(Boolean, default=True, nullable=False)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    day = relationship("CourseDay", back_populates="attendance_sessions")
    records = relationship("AttendanceRecord", back_populates="session", cascade="all, delete-orphan")


class AttendanceRecord(Base):
    __tablename__ = "attendance_records"
    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("attendance_sessions.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    status = Column(String(16), default="present", nullable=False)  # present | absent
    marked_via = Column(String(24), default="code", nullable=False)  # code | manual
    marked_at = Column(DateTime, default=utcnow)

    session = relationship("AttendanceSession", back_populates="records")
    __table_args__ = (UniqueConstraint("session_id", "user_id", name="uq_session_user_attendance"),)


class ExternalSolvedProblem(Base):
    __tablename__ = "external_solved_problems"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    platform = Column(String(32), nullable=False)  # leetcode | codechef | codeforces | gfg
    problem_key = Column(String(200), nullable=False)  # normalized slug or problem id
    verified_via = Column(String(24), default="sync", nullable=False)  # sync | manual
    solved_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("user_id", "platform", "problem_key", name="uq_user_ext_problem"),)
