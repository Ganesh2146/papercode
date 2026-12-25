from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.orm import relationship
from .database import Base


def utcnow():
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, index=True, nullable=False)
    email = Column(String(120), unique=True, index=True, nullable=False)
    password_hash = Column(String(256), nullable=False)
    role = Column(String(16), default="student", nullable=False)  # student | admin
    tier = Column(String(16), default="free", nullable=False)  # free | plus | pro
    xp = Column(Integer, default=0, nullable=False)
    streak_days = Column(Integer, default=1, nullable=False)
    created_at = Column(DateTime, default=utcnow)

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
