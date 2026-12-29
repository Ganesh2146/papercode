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
