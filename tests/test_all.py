#!/usr/bin/env python3
"""AI Content Platform — Comprehensive Integration Tests.

Tests all modules: database, job queue, API manager, automation,
Long Video Studio, Language Learning Studio, and server endpoints.
"""
import sys
import os
from pathlib import Path

# Add app directory to path
APP_DIR = Path(__file__).parent.parent / "app"
sys.path.insert(0, str(APP_DIR))

passed = 0
failed = 0
errors = []


def test(name, condition, detail=""):
    global passed, failed, errors
    if condition:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        msg = f"✗ {name}"
        if detail:
            msg += f" — {detail}"
        errors.append(msg)
        print(f"  {msg}")


def section(title):
    print(f"\n{'=' * 60}")
    print(f"  {title}")
    print(f"{'=' * 60}")


# =====================================================================
# 1. Database Layer
# =====================================================================
section("1. Database Layer")

try:
    from db import initialize_database, execute, fetch_one, fetch_all
    initialize_database()
    test("Database initializes", True)
except Exception as e:
    test("Database initializes", False, str(e))

# Check all tables exist
try:
    tables = fetch_all("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    table_names = [t["name"] for t in tables]
    expected_tables = [
        "projects", "stories", "characters", "chapters", "scenes",
        "generated_assets", "final_videos", "language_courses", "lessons",
        "youtube_channels", "api_keys", "api_usage", "jobs", "schedules",
        "logs", "automation_settings"
    ]
    for table in expected_tables:
        test(f"Table '{table}' exists", table in table_names)
except Exception as e:
    test("Tables exist", False, str(e))


# =====================================================================
# 2. Models
# =====================================================================
section("2. Models")

try:
    from models import (
        Project, Story, Character, Chapter, Scene,
        GeneratedAsset, FinalVideo, LanguageCourse, Lesson,
        YouTubeChannel, APIKey, Job, Schedule,
        AutomationSetting, Log, get_dashboard_stats
    )
    test("All models import", True)
except Exception as e:
    test("All models import", False, str(e))

# Test Project CRUD
try:
    p = Project(type="test", status="pending", title="Test Project")
    pid = p.save()
    test("Project save", pid is not None and pid > 0)
    p2 = Project.get(pid)
    test("Project get", p2 is not None and p2.title == "Test Project")
    projects = Project.list_all()
    test("Project list", len(projects) > 0)
except Exception as e:
    test("Project CRUD", False, str(e))

# Test Job CRUD
try:
    j = Job(project_id=1, job_type="test", status="pending")
    jid = j.save()
    test("Job save", jid is not None)
    j2 = Job.get(jid)
    test("Job get", j2 is not None)
    jobs = Job.list_all()
    test("Job list", len(jobs) > 0)
except Exception as e:
    test("Job CRUD", False, str(e))

# Test AutomationSetting
try:
    AutomationSetting.set_value("test_key", "1")
    val = AutomationSetting.get_value("test_key", "0")
    test("AutomationSetting set/get", val == "1")
    enabled = AutomationSetting.is_enabled("test_key")
    test("AutomationSetting is_enabled", enabled is True)
    settings = AutomationSetting.list_all()
    test("AutomationSetting list", len(settings) > 0)
except Exception as e:
    test("AutomationSetting CRUD", False, str(e))

# Test dashboard stats
try:
    stats = get_dashboard_stats()
    test("Dashboard stats", isinstance(stats, dict))
except Exception as e:
    test("Dashboard stats", False, str(e))


# =====================================================================
# 3. Job Queue
# =====================================================================
section("3. Job Queue")

try:
    from job_queue import queue_job, get_worker, JobWorker
    test("Job queue imports", True)
except Exception as e:
    test("Job queue imports", False, str(e))

try:
    job_id = queue_job("test", project_id=1)
    test("Queue job", job_id is not None)
except Exception as e:
    test("Queue job", False, str(e))


# =====================================================================
# 4. API Manager
# =====================================================================
section("4. API Manager")

try:
    from api_manager import (
        is_free_only_mode, is_free_provider,
        can_use_provider, get_available_keys,
        record_api_usage, get_api_usage_stats,
        get_provider_status, add_api_key, remove_api_key
    )
    test("API manager imports", True)
except Exception as e:
    test("API manager imports", False, str(e))

try:
    free_only = is_free_only_mode()
    test("Free-only mode default", free_only is True)
except Exception as e:
    test("Free-only mode default", False, str(e))

try:
    pollinations_free = is_free_provider("pollinations")
    test("Pollinations is free", pollinations_free is True)
    gemini_free = is_free_provider("gemini")
    test("Gemini is not free", gemini_free is False)
except Exception as e:
    test("Provider detection", False, str(e))


# =====================================================================
# 5. Provider Adapters
# =====================================================================
section("5. Provider Adapters")

try:
    from providers.base import TextProvider, ImageProvider, VoiceProvider
    test("Provider base classes import", True)
except Exception as e:
    test("Provider base classes import", False, str(e))

try:
    from providers.text import GeminiTextProvider, OpenAITextProvider, PollinationsTextProvider
    test("Text providers import", True)
except Exception as e:
    test("Text providers import", False, str(e))

try:
    from providers.image import PollinationsImageProvider, PexelsImageProvider
    test("Image providers import", True)
except Exception as e:
    test("Image providers import", False, str(e))

try:
    from providers.voice import EdgeTTSProvider
    test("Voice provider import", True)
except Exception as e:
    test("Voice provider import", False, str(e))

try:
    from providers.ocr import TesseractOCRProvider
    test("OCR provider import", True)
except Exception as e:
    test("OCR provider import", False, str(e))


# =====================================================================
# 6. Automation Manager
# =====================================================================
section("6. Automation Manager")

try:
    from automation import AutomationManager, get_automation_manager
    am = AutomationManager()
    test("AutomationManager creates", True)
except Exception as e:
    test("AutomationManager creates", False, str(e))

try:
    settings = am.get_all_settings()
    test("Get all settings", len(settings) >= 22)
except Exception as e:
    test("Get all settings", False, str(e))

try:
    gates = am.get_approval_gates()
    all_off = all(v is False for v in gates.values())
    test("Approval gates OFF by default", all_off)
except Exception as e:
    test("Approval gates OFF by default", False, str(e))

try:
    features = am.get_auto_features()
    all_on = all(v is True for v in features.values())
    test("Auto features ON by default", all_on)
except Exception as e:
    test("Auto features ON by default", False, str(e))

try:
    free_only = am.get_free_only_mode()
    test("Free-only mode ON", free_only is True)
except Exception as e:
    test("Free-only mode ON", False, str(e))

try:
    am.set_setting("test_auto", "1")
    val = am.get_setting("test_auto")
    test("Set/get setting", val is not None and val["enabled"] is True)
except Exception as e:
    test("Set/get setting", False, str(e))


# =====================================================================
# 7. Long Video Studio
# =====================================================================
section("7. Long Video Studio")

try:
    from long_video.project import ProjectManager
    from long_video.document import DocumentExtractor
    from long_video.characters import CharacterBible
    from long_video.storyboard import StoryboardGenerator
    from long_video.scene_gen import SceneGenerator
    from long_video.audio import AudioProducer
    from long_video.renderer import LongVideoRenderer
    from long_video.quality import QualityChecker
    from long_video.publish import Publisher
    test("All long_video modules import", True)
except Exception as e:
    test("All long_video modules import", False, str(e))

try:
    pm = ProjectManager()
    project = pm.create_project(
        topic="Integration Test Story",
        genre="fantasy",
        language="en",
        duration_minutes=10
    )
    test("Create long video project", project.id is not None)
except Exception as e:
    test("Create long video project", False, str(e))

try:
    projects = pm.list_projects()
    test("List long video projects", len(projects) > 0)
except Exception as e:
    test("List long video projects", False, str(e))

try:
    cb = CharacterBible()
    test("CharacterBible creates", True)
except Exception as e:
    test("CharacterBible creates", False, str(e))

try:
    sg = StoryboardGenerator()
    test("StoryboardGenerator creates", True)
except Exception as e:
    test("StoryboardGenerator creates", False, str(e))


# =====================================================================
# 8. Language Learning Studio
# =====================================================================
section("8. Language Learning Studio")

try:
    from language.curriculum import CurriculumGenerator
    from language.lesson import LessonGenerator
    from language.video_gen import LessonVideoGenerator
    from language.scheduler import LessonScheduler
    test("All language modules import", True)
except Exception as e:
    test("All language modules import", False, str(e))

try:
    cg = CurriculumGenerator()
    course = cg.create_course("Spanish", "English", "A1", "A2", 100, 5)
    test("Create language course", course.id is not None)
except Exception as e:
    test("Create language course", False, str(e))

try:
    courses = cg.list_courses()
    test("List language courses", len(courses) > 0)
except Exception as e:
    test("List language courses", False, str(e))


# =====================================================================
# 9. Server Endpoints
# =====================================================================
section("9. Server Syntax Check")

try:
    import py_compile
    py_compile.compile(str(APP_DIR / "server.py"), doraise=True)
    test("server.py syntax", True)
except Exception as e:
    test("server.py syntax", False, str(e))

try:
    import py_compile
    py_compile.compile(str(APP_DIR / "vps_server.py"), doraise=True)
    test("vps_server.py syntax", True)
except Exception as e:
    test("vps_server.py syntax", False, str(e))


# =====================================================================
# 10. VPS Deployment
# =====================================================================
section("10. VPS Deployment")

try:
    deploy_path = APP_DIR.parent / "vps" / "deploy.sh"
    test("deploy.sh exists", deploy_path.exists())
    test("deploy.sh is executable", os.access(deploy_path, os.X_OK))
except Exception as e:
    test("deploy.sh check", False, str(e))


# =====================================================================
# Summary
# =====================================================================
section("TEST SUMMARY")

total = passed + failed
print(f"\n  Total:  {total}")
print(f"  Passed: {passed}")
print(f"  Failed: {failed}")

if errors:
    print(f"\n  Failures:")
    for err in errors:
        print(f"    {err}")

if failed == 0:
    print(f"\n  ✓ ALL TESTS PASSED!")
else:
    print(f"\n  ✗ {failed} TEST(S) FAILED")

print()
sys.exit(0 if failed == 0 else 1)
