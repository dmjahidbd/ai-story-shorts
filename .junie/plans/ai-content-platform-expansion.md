---
sessionId: session-261121-160738-125l
---

# Requirements

## Overview & Goals

Transform the existing AI Story Shorts project into a complete, modular, AI-powered content production and YouTube automation platform with three production systems:

1. **AI Shorts Studio** — preserve and improve existing functionality
2. **AI Long Video Studio** — generate 10-60 minute videos from stories or uploaded documents
3. **Language Learning Studio** — 100-day language learning challenges with daily Shorts

All three operate independently while sharing common infrastructure (AI providers, YouTube channels, job queue, rendering, dashboard).

## Key Goals
- **Full automation by default** — no manual approval required unless configured
- **Free API priority** — FREE_ONLY_MODE=TRUE; pause on quota limits, resume after reset
- **Cloud execution** — run on VPS 24/7; Mac only for development
- **Resume after interruption** — never lose completed scenes or assets
- **Multi-channel support** — independent YouTube channels per module
- **Character consistency** — maintain visual identity across long-form projects

## User Stories
- As a content creator, I want to generate 3 Shorts per day automatically without manual review
- As a storyteller, I want to upload a PDF and get a complete 30-minute narrated video with consistent characters
- As a language teacher, I want to create a 100-day German course that publishes 4-5 Shorts daily to a dedicated channel
- As an operator, I want to monitor all production from a single dashboard and see API usage, failed jobs, and storage
- As a user of free APIs, I want jobs to pause when quota is exhausted and resume automatically after reset

## Functional Requirements

### Shared Infrastructure
- SQLite database for projects, scenes, characters, lessons, jobs, schedules
- Custom job queue with retry, resume, and per-scene regeneration
- Centralized API management with usage tracking, quota limits, and reset detection
- Global automation settings (all ON by default; manual approval configurable per stage)
- YouTube channel management with per-channel settings

### AI Shorts Studio
- Preserve all existing functionality (pipeline.py, server.py, providers, rendering)
- Migrate state from JSON files to SQLite database
- Continue supporting 3 Shorts/day with automatic YouTube upload

### AI Long Video Studio
- Create projects from AI-generated stories or uploaded documents (PDF, DOCX, TXT, images with OCR)
- Automatic character bible generation with reference images
- Storyboard generation: chapters → scenes → dialogue segments
- Per-scene generation with status tracking (pending, processing, completed, failed, waiting)
- Regenerate individual failed scenes without losing completed work
- Automatic video editing: merge 50-100+ clips with audio sync, transitions, subtitles
- Output: 1920×1080, 30fps, with thumbnail and metadata
- YouTube upload with title, description, tags, scheduling

### Language Learning Studio
- 100-day challenge configuration (target language, explanation language, CEFR levels)
- Automatic curriculum generation with progressive lessons
- Daily lesson video generation (4-5 Shorts per day)
- Dual-language subtitles, pronunciation guidance
- Multi-channel support for different languages
- Duplicate prevention across challenge days

## Non-Functional Requirements
- **Free-only mode**: Never use paid APIs unless FREE_ONLY_MODE is explicitly disabled
- **Quota management**: Track daily usage, pause on limits, resume after reset
- **Persistence**: All state in SQLite; survive server restarts
- **Security**: API keys in config, never exposed to frontend; OAuth credentials protected
- **Cost control**: Cache results, reuse assets, avoid duplicate API calls
- **Reliability**: Structured logging, error reporting, job monitoring

## Scope

### In Scope
- All three production modules with full automation
- Shared dashboard with 11+ sections
- SQLite database and job queue
- API management and quota tracking
- YouTube multi-channel management
- Cloud deployment on VPS
- Free API priority with automatic pause/resume

### Out of Scope
- Multi-user collaboration
- Mobile app
- Paid API auto-selection
- Real-time video streaming
- Social media platforms other than YouTube

# Technical Design

## Current Implementation

**Backend**: `app/server.py` (1079 lines) — FastAPI with threading-based scheduling, JSON file state
**Pipeline**: `app/pipeline.py` (1016 lines) — topic→script→TTS→images→FFmpeg render→metadata
**Providers**: Gemini (primary), OpenAI, Claude, Groq, OpenRouter, Pollinations (keyless fallback)
**Images**: Pollinations (free), Pexels (stock), Gemini, OpenAI
**Rendering**: Local FFmpeg, Rendi cloud, or remote VPS server
**YouTube**: OAuth-based upload via `app/youtube.py`
**Frontend**: Single-page app (`app/static/`) — vanilla JS + HTML + CSS
**State**: JSON files only (`keys.json`, `channels.json`, `uploads.json`, `state.json`, `usage.json`)
**VPS**: `vps/render_server.py` — remote rendering only

## Architecture Decisions

1. **SQLite database** — zero-config, file-based, sufficient for single-server deployment
2. **Custom SQLite job queue** — no extra dependencies; background worker thread in server.py
3. **Extend current SPA** — add tabbed navigation; keep vanilla JS
4. **Shared infrastructure first** — database, queue, API management, dashboard skeleton before modules
5. **Provider adapters** — existing pattern (gemini_generate, compat_json, anthropic_json) extended to new providers
6. **Free-only enforcement** — centralized API manager tracks free/paid classification and blocks paid calls

## Database Schema (SQLite)

**Core tables:**
- `projects` — id, type (short/long/language), status, created_at, config (JSON)
- `stories` — id, project_id, content, genre, language, duration_target, status
- `characters` — id, project_id, name, description, voice_profile, reference_image_path, traits (JSON)
- `chapters` — id, story_id, title, order, summary
- `scenes` — id, chapter_id, story_id, number, dialogue, narration, characters (JSON), location, visual_prompt, audio_requirements, estimated_duration, status, previous_scene_id, next_scene_id, generation_prompt (JSON)
- `generated_assets` — id, scene_id, type (image/video/audio/music/sfx), path, status, provider, created_at
- `final_videos` — id, project_id, path, duration, thumbnail_path, metadata (JSON), status
- `language_courses` — id, target_language, explanation_language, start_level, target_level, duration_days, shorts_per_day, channel_id, status
- `lessons` — id, course_id, day_number, video_number, topic, category, script, status, published
- `youtube_channels` — id, name, channel_id, token_file, category, language, linked_module, daily_target, schedule, privacy, playlist
- `api_keys` — id, provider, model, key (hashed), label, free_only, daily_limit, daily_used, rate_limit, reset_time, failed_requests, last_used
- `api_usage` — id, date, provider, model, key_id, ok, error, tokens_used, cost_estimate
- `jobs` — id, project_id, type, scene_id, status, retry_count, error, queued_at, started_at, completed_at, next_retry
- `schedules` — id, module, channel_id, cron_expression, next_run, enabled
- `logs` — id, timestamp, level, module, message, error

## Proposed Changes

### Phase 1: Project Inspection (Complete)
- Already done — full codebase analyzed

### Phase 2: Technical Architecture & Database
- Create `app/db.py` — SQLite connection, schema creation, migration system
- Create `app/models.py` — Python dataclasses for all entities
- Create `app/migrations/` — versioned migration scripts
- Migrate existing JSON state to database on first run

### Phase 3: Shared Infrastructure
- Create `app/job_queue.py` — SQLite-based job queue with worker thread
- Create `app/api_manager.py` — centralized API tracking, quota management, free-only enforcement
- Create `app/providers/` — adapter pattern for all AI providers (text, image, voice, video, OCR)
- Update `app/server.py` — add database initialization, job worker, new API endpoints
- Update `app/static/` — new dashboard with tabbed navigation

### Phase 4: Long Video Studio — Core
- Create `app/long_video/project.py` — project creation, story generation
- Create `app/long_video/document.py` — PDF/DOCX/TXT extraction, OCR
- Create `app/long_video/characters.py` — character bible, reference images
- Create `app/long_video/storyboard.py` — chapter/scene breakdown
- Add API endpoints for long video management
- Add dashboard section for Long Video Studio

### Phase 5: Long Video Studio — Generation
- Create `app/long_video/scene_gen.py` — per-scene asset generation
- Create `app/long_video/audio.py` — narration, dialogue, music, SFX
- Create `app/long_video/renderer.py` — clip assembly, transitions, subtitles
- Integrate with job queue for per-scene processing
- Add retry and resume logic

### Phase 6: Long Video Studio — Publishing
- Create `app/long_video/publish.py` — YouTube upload, metadata, scheduling
- Add quality checks before publishing
- Integrate with existing YouTube upload infrastructure

### Phase 7: Language Learning Studio
- Create `app/language/curriculum.py` — 100-day plan generation
- Create `app/language/lesson.py` — lesson script, translation, pronunciation
- Create `app/language/video_gen.py` — lesson video generation
- Create `app/language/scheduler.py` — daily publishing schedule
- Add dashboard section for Language Learning Studio

### Phase 8: Global Automation & Channel Management
- Create `app/automation.py` — global settings, approval gates
- Update `app/server.py` — channel management endpoints
- Add dashboard sections for automation, channels, API management

### Phase 9: Cloud Execution & Deployment
- Update `vps/` — full server deployment (not just rendering)
- Create `app/vps_server.py` — VPS-specific server configuration
- Update deployment scripts
- Add health checks and monitoring

### Phase 10: Testing & Integration
- Test all modules independently
- Integration tests for cross-module workflows
- Fix any issues

## File Structure

```
ai-story-shorts/
├── app/
│   ├── server.py              ← extended: new endpoints, job worker
│   ├── pipeline.py            ← existing Shorts pipeline (preserved)
│   ├── youtube.py             ← existing upload (preserved)
│   ├── youtube_auth.py        ← existing OAuth (preserved)
│   ├── claude_provider.py     ← existing (preserved)
│   ├── render_backends.py     ← existing (preserved)
│   │
│   ├── db.py                  ← NEW: SQLite connection, schema, migrations
│   ├── models.py              ← NEW: dataclasses for all entities
│   ├── job_queue.py           ← NEW: SQLite job queue + worker
│   ├── api_manager.py         ← NEW: API tracking, quota, free-only
│   ├── automation.py          ← NEW: global settings, approval gates
│   ├── vps_server.py          ← NEW: VPS server configuration
│   │
│   ├── providers/             ← NEW: adapter pattern
│   │   ├── base.py
│   │   ├── text.py
│   │   ├── image.py
│   │   ├── voice.py
│   │   ├── video.py
│   │   └── ocr.py
│   │
│   ├── long_video/            ← NEW: Long Video Studio
│   │   ├── project.py
│   │   ├── document.py
│   │   ├── characters.py
│   │   ├── storyboard.py
│   │   ├── scene_gen.py
│   │   ├── audio.py
│   │   ├── renderer.py
│   │   └── publish.py
│   │
│   ├── language/              ← NEW: Language Learning Studio
│   │   ├── curriculum.py
│   │   ├── lesson.py
│   │   ├── video_gen.py
│   │   └── scheduler.py
│   │
│   ├── migrations/            ← NEW: database migrations
│   │   ├── 001_initial.sql
│   │   └── ...
│   │
│   ├── static/                ← extended: new dashboard
│   │   ├── index.html         ← new tabbed navigation
│   │   ├── app.js             ← extended with new modules
│   │   └── style.css          ← extended styles
│   │
│   ├── config.defaults.json   ← extended: new module defaults
│   └── config.json            ← per-machine overrides
│
├── vps/                       ← extended: full VPS deployment
│   ├── render_server.py       ← existing (preserved)
│   └── deploy.sh              ← NEW: full deployment
│
├── scripts/                   ← extended
│   ├── deploy_vps.sh          ← updated
│   └── update_from_github.sh  ← updated
│
├── output/                    ← existing: generated videos
├── requirements.txt           ← extended: new dependencies
└── PROJECT_PROGRESS.md        ← NEW: development tracking
```

## Architecture Diagram

```mermaid
graph LR
    subgraph Dashboard
        D[Web UI] --> S[FastAPI Server]
    end
    
    subgraph Server
        S --> DB[(SQLite)]
        S --> JQ[Job Queue]
        S --> AM[API Manager]
        S --> Auto[Automation Settings]
    end
    
    subgraph Workers
        JQ --> SS[Shorts Studio]
        JQ --> LS[Long Video Studio]
        JQ --> LL[Language Studio]
    end
    
    subgraph Providers
        SS --> PT[Text Providers]
        SS --> PI[Image Providers]
        SS --> PV[Voice Providers]
        SS --> FF[FFmpeg]
        LS --> PT
        LS --> PI
        LS --> PV
        LS --> FF
        LL --> PT
        LL --> PV
        LL --> FF
    end
    
    subgraph Publish
        SS --> YT[YouTube Upload]
        LS --> YT
        LL --> YT
    end
    
    AM --> PT
    AM --> PI
    AM --> PV
```

## Key Patterns

1. **Provider Adapters** — each provider type (text, image, voice) has a base class; implementations handle their own auth, rate limits, and errors
2. **Job Queue** — SQLite table with status column; worker thread polls for pending jobs; supports per-scene retry
3. **API Manager** — tracks daily usage per key; blocks paid APIs when FREE_ONLY_MODE=TRUE; detects quota resets
4. **Automation Gates** — each stage checks `require_<stage>_approval` setting; if OFF, continues automatically
5. **Migration System** — versioned SQL scripts; runs on startup; preserves existing data
6. **Resume Logic** — each job records progress; on restart, failed jobs are re-queued, completed jobs are skipped

# Testing

## Validation Approach

After each phase, verify:
1. Existing Shorts pipeline still works (regression test)
2. New functionality works independently
3. Database migrations run correctly
4. Job queue processes jobs and handles failures

## Key Scenarios

### Shorts Studio (Regression)
- Generate a Short with existing pipeline
- Upload to YouTube
- Verify no breaking changes

### Long Video Studio
- Create project from AI-generated story
- Upload a PDF and extract text
- Generate character bible with reference images
- Create storyboard with 50+ scenes
- Generate individual scenes
- Regenerate a failed scene without losing others
- Assemble final video with audio sync
- Upload to YouTube

### Language Learning Studio
- Create a 100-day German course (A1→A2)
- Generate Day 1 lessons (5 Shorts)
- Verify dual-language subtitles
- Schedule daily publishing
- Verify no duplicate lessons

### API Management
- Verify FREE_ONLY_MODE blocks paid APIs
- Verify quota tracking and pause on limit
- Verify resume after reset

### Job Queue
- Verify jobs persist across restarts
- Verify per-scene retry works
- Verify failed jobs don't block the queue

## Test Changes
- Add `tests/` directory with unit tests for each module
- Mock API providers for testing without real API calls
- Integration tests for end-to-end workflows with mock providers
- Regression tests for existing Shorts pipeline

# Delivery Steps

### ✓ Step 1: Phase 2: Database Layer & Models
Create the SQLite database layer, schema, models, and migration system — the foundation for all new modules.

**Database & Schema:**
- Create `app/db.py` with SQLite connection management, schema creation, and migration runner
- Define all core tables: projects, stories, characters, chapters, scenes, generated_assets, final_videos, language_courses, lessons, youtube_channels, api_keys, api_usage, jobs, schedules, logs
- Create `app/migrations/001_initial.sql` with the complete schema
- Add migration version tracking table

**Models:**
- Create `app/models.py` with Python dataclasses for all entities (Project, Story, Character, Scene, Lesson, Job, etc.)
- Add helper methods for common queries (get_pending_jobs, get_project_scenes, etc.)

**State Migration:**
- Create migration script to import existing JSON state (keys.json, channels.json, uploads.json, usage.json) into the new database
- Add auto-migration on first server startup
- Preserve all existing JSON files as fallback

**Testing:**
- ✅ Database creates correctly from scratch
- ✅ Migration runs and creates all 16 tables
- ✅ Dashboard stats query works

### ✓ Step 2: Phase 3: Shared Infrastructure
Build the job queue, API manager, provider adapters, and dashboard skeleton — the shared platform all modules depend on.

**Job Queue:**
- ✅ Create `app/job_queue.py` with SQLite-based job queue
- ✅ Implement JobWorker class with background thread that polls for pending jobs
- ✅ Support job statuses: pending, processing, completed, failed, waiting_for_reset
- ✅ Add retry logic with exponential backoff
- ✅ Add per-scene regeneration (regenerate only failed scenes)
- ✅ Persist job state to survive restarts

**API Manager:**
- ✅ Create `app/api_manager.py` with centralized API tracking
- ✅ Track daily usage per key, provider, and model
- ✅ Implement FREE_ONLY_MODE enforcement (block paid APIs)
- ✅ Detect quota exhaustion and pause affected jobs
- ✅ Track reset times and auto-resume
- ✅ Add `free_only` flag to API key entries

**Provider Adapters:**
- ✅ Create `app/providers/base.py` with abstract base classes (TextProvider, ImageProvider, VoiceProvider, OCRProvider)
- ✅ Create `app/providers/text.py` — wrap existing Gemini, OpenAI, Claude, Groq, OpenRouter, Pollinations
- ✅ Create `app/providers/image.py` — wrap existing Pollinations, Pexels, Gemini, OpenAI
- ✅ Create `app/providers/voice.py` — wrap existing edge-tts
- ✅ Create `app/providers/ocr.py` — add Tesseract or free OCR service

**Dashboard:**
- ✅ Updated `app/static/index.html` (372 lines) — 10-tab navigation: Dashboard, Shorts Studio, Long Video, Language, Channels, API Keys, Automation, Scheduler, History, Logs
- ✅ Updated `app/static/app.js` (842 lines) — full tab navigation, wizard, channels, keys, AI settings, Long Video Studio, Language Learning Studio, API management, automation, scheduler, history
- ✅ Updated `app/static/style.css` (292 lines) — tab bar, stats grid, 2-column layout, action buttons
- ✅ Deployed to VPS (aistudio.dhakaexpressbd.net) and server restarted

**Server Integration:**
- ✅ Update `app/server.py` to initialize database, job worker, and API manager on startup
- ✅ Add new API endpoints: /api/platform/stats, /api/platform/jobs, /api/platform/api_keys, /api/platform/api_usage, /api/platform/automation, /api/platform/channels, /api/platform/logs, /api/platform/projects, /api/platform/health
- ✅ Preserve all existing endpoints (no breaking changes)

**Testing:**
- ✅ All imports work correctly
- ✅ FREE_ONLY_MODE defaults to True
- ✅ Free provider detection works (Pollinations=True, Gemini=False)
- ✅ 22 automation settings loaded from database
- ✅ Dashboard stats query returns correct structure
- ✅ VPS server restarted successfully, new dashboard files deployed

### ✓ Step 3: Phase 4: Long Video Studio — Core
Build the Long Video Studio core: project creation, story generation, document extraction, character bible, and storyboard.

**Project Creation:**
- ✅ Create `app/long_video/project.py` (328 lines) with ProjectManager class
- ✅ Support two creation methods: AI-generated story or uploaded document
- ✅ AI generation: topic, genre, language, duration, audience, style → complete story
- ✅ Store projects in database with config JSON

**Document Extraction:**
- ✅ Create `app/long_video/document.py` (340 lines) with DocumentExtractor class
- ✅ Support PDF, DOCX, TXT, JPG, PNG extraction
- ✅ Add OCR for scanned documents (Tesseract or free API)
- ✅ Preserve reading order, paragraphs, dialogue, character names
- ✅ Report extraction quality; don't invent missing content

**Character Bible:**
- ✅ Create `app/long_video/characters.py` (374 lines) with CharacterBible class
- ✅ Auto-detect characters from story text
- ✅ Generate character profiles: name, age, appearance, voice, personality, reference image
- ✅ Generate reference images using AI image providers
- ✅ Store character IDs for consistency across scenes
- ✅ Support manual character editing via dashboard

**Storyboard Generation:**
- ✅ Create `app/long_video/storyboard.py` (386 lines) with StoryboardGenerator class
- ✅ Divide story into chapters, scenes, dialogue segments, narration segments
- ✅ Generate per-scene metadata: ID, chapter, number, dialogue, narration, characters, location, visual prompt, audio requirements, estimated duration, continuity links
- ✅ Ensure no dialogue is omitted; maintain story sequence
- ✅ Store storyboard in database

**API Endpoints (added to server.py):**
- ✅ POST /api/long_video/projects — create project
- ✅ GET /api/long_video/projects — list projects
- ✅ GET /api/long_video/projects/{id} — project detail
- ✅ POST /api/long_video/projects/{id}/upload_doc — upload document
- ✅ POST /api/long_video/projects/{id}/generate_story — AI story generation
- ✅ POST /api/long_video/projects/{id}/characters — generate character bible
- ✅ POST /api/long_video/projects/{id}/characters/images — generate reference images
- ✅ GET /api/long_video/projects/{id}/characters — get character bible
- ✅ POST /api/long_video/projects/{id}/storyboard — generate storyboard
- ✅ GET /api/long_video/projects/{id}/storyboard — get storyboard
- ✅ GET /api/long_video/projects/{id}/scenes — list scenes
- ✅ GET /api/long_video/projects/{id}/progress — generation progress
- ✅ POST /api/long_video/projects/{id}/scenes/{scene_id}/regenerate — regenerate scene

**Testing:**
- ✅ All imports work correctly
- ✅ Test project creation works
- ✅ Project listing works
- ✅ server.py syntax verified

### ✓ Step 4: Phase 5: Long Video Studio — Scene Generation
Build per-scene asset generation, audio production, clip assembly, and rendering for long-form videos.

**Scene Generation:**
- ✅ Create `app/long_video/scene_gen.py` (228 lines) with SceneGenerator class
- ✅ Generate visual assets per scene (images or video clips)
- ✅ Use character reference images for consistency
- ✅ Support multiple shots per scene
- ✅ Track generation status per scene
- ✅ Save assets to project directory

**Audio Production:**
- ✅ Create `app/long_video/audio.py` (261 lines) with AudioProducer class
- ✅ Generate narration per scene using edge-tts
- ✅ Support character-specific voices
- ✅ Generate background music (free sources)
- ✅ Generate sound effects
- ✅ Synchronize audio with video timing

**Clip Assembly:**
- ✅ Create `app/long_video/renderer.py` (305 lines) with LongVideoRenderer class
- ✅ Reuse existing FFmpeg infrastructure from `pipeline.py` and `render_backends.py`
- ✅ Assemble clips in correct order with transitions
- ✅ Add audio synchronization
- ✅ Generate subtitles (SRT format)
- ✅ Add intro/outro
- ✅ Support 16:9 landscape, 1080p, 30fps
- ✅ Output: final video, subtitle file, thumbnail, metadata, production report

**API Endpoints (added to server.py):**
- ✅ POST /api/long_video/projects/{id}/generate_all — generate all scene assets
- ✅ POST /api/long_video/projects/{id}/generate_audio — generate all audio
- ✅ POST /api/long_video/projects/{id}/assemble — assemble final video

**Testing:**
- ✅ All imports work correctly
- ✅ SceneGenerator, AudioProducer, LongVideoRenderer instantiate correctly

### ✓ Step 5: Phase 6: Long Video Studio — Publishing
Build YouTube upload, quality checks, scheduling, and metadata generation for long-form videos.

**Quality Checks:**
- ✅ Create `app/long_video/quality.py` (128 lines) with QualityChecker class
- ✅ Check video file exists
- ✅ Check video duration matches target
- ✅ Check scene completion
- ✅ Check thumbnail exists
- ✅ Check subtitles exist
- ✅ Report issues before publishing

**YouTube Publishing:**
- ✅ Create `app/long_video/publish.py` (200 lines) with Publisher class
- ✅ Reuse existing `youtube.py` upload infrastructure
- ✅ Generate title, description, tags, hashtags via AI
- ✅ Support immediate, scheduled, private, and unlisted uploads
- ✅ Save YouTube video ID and status

**API Endpoints (added to server.py):**
- ✅ POST /api/long_video/projects/{id}/quality_check — run quality checks
- ✅ POST /api/long_video/projects/{id}/upload — upload to YouTube
- ✅ GET /api/long_video/projects/{id}/upload_status — upload status

**Testing:**
- ✅ All imports work correctly

### ✓ Step 6: Phase 7: Language Learning Studio
Build the Language Learning Studio with 100-day curriculum, lesson generation, video production, and daily publishing.

**Curriculum Generation:**
- ✅ Create `app/language/curriculum.py` (232 lines) with CurriculumGenerator class
- ✅ Support CEFR levels (A1-C2) with progressive learning
- ✅ Generate 100-day learning plan with 4-5 Shorts per day
- ✅ Categories: vocabulary, grammar, pronunciation, listening, speaking, quizzes, revision
- ✅ Avoid repetition; track generated lessons

**Lesson Generation:**
- ✅ Create `app/language/lesson.py` (134 lines) with LessonGenerator class
- ✅ Generate educational script per lesson
- ✅ Include target language vocabulary, translation, pronunciation
- ✅ Generate quiz/practice exercises

**Video Generation:**
- ✅ Create `app/language/video_gen.py` (216 lines) with LessonVideoGenerator class
- ✅ Generate voice narration in target language
- ✅ Generate visual assets
- ✅ Render videos using FFmpeg (1080x1920 Shorts format)

**Daily Publishing:**
- ✅ Create `app/language/scheduler.py` (148 lines) with LessonScheduler class
- ✅ Generate lessons in advance
- ✅ Schedule 4-5 Shorts per day
- ✅ Prevent duplicate publishing

**API Endpoints (added to server.py):**
- ✅ POST /api/language/courses — create course
- ✅ GET /api/language/courses — list courses
- ✅ GET /api/language/courses/{id} — course detail
- ✅ POST /api/language/courses/{id}/generate_curriculum — generate plan
- ✅ POST /api/language/courses/{id}/generate_day/{day} — generate day's lessons
- ✅ POST /api/language/courses/{id}/publish_day/{day} — publish day's lessons
- ✅ GET /api/language/courses/{id}/progress — course progress

**Testing:**
- ✅ All imports work correctly

### ✓ Step 7: Phase 8: Global Automation & Channel Management
Build global automation settings, channel management, API management dashboard, and cross-module coordination.

**Automation Settings:**
- Create `app/automation.py` with AutomationManager class
- Store settings in database (not JSON)
- Default all automation ON, all manual approvals OFF
- Support per-stage approval gates
- Settings configurable via dashboard
- No code changes needed to modify settings

**Channel Management:**
- Update existing channel management to use database
- Support per-channel: name, ID, OAuth, category, language, linked module, daily target, schedule, privacy, playlist
- Link channels to production modules
- Prevent wrong-channel uploads

**API Management Dashboard:**
- Add API management section to dashboard
- Show provider list with status
- Show daily usage per key
- Show quota remaining
- Show rate limits and reset times
- Show failed requests
- Show estimated costs
- Allow adding/removing keys
- Show FREE_ONLY_MODE status

**Scheduler Dashboard:**
- Add scheduler section to dashboard
- Show upcoming scheduled jobs
- Show active schedules
- Allow enabling/disabling schedules
- Show next run times

**History & Storage:**
- Add generation history section
- Show all generated videos across modules
- Show storage usage
- Allow cleanup of temporary files

**Logs & Errors:**
- Add logs section to dashboard
- Show error reports
- Show job failures
- Allow log filtering

**API Endpoints:**
- GET /api/automation — get automation settings
- POST /api/automation — update automation settings
- GET /api/api_usage — get API usage stats
- GET /api/schedules — get all schedules
- POST /api/schedules — create/update schedule
- DELETE /api/schedules/{id} — delete schedule
- GET /api/history — get generation history
- GET /api/storage — get storage usage
- GET /api/logs — get logs

**Testing:**
- Verify automation settings work correctly
- Verify approval gates pause at correct stages
- Verify channel management works
- Verify API management dashboard shows correct data
- Verify scheduler works across modules

### ✓ Step 8: Phase 9: Cloud Deployment
Update VPS deployment for full server operation, not just rendering. Add health checks and monitoring.

**VPS Server:**
- Create `app/vps_server.py` with VPS-specific configuration
- Support running the full server on VPS (not just rendering)
- Add environment-based configuration
- Support separate local dev and cloud production

**Deployment Scripts:**
- Update `scripts/deploy_vps.sh` for full deployment
- Update `vps/deploy.sh` with installation and setup
- Add database migration on deployment
- Add automatic restart on code update

**Health Checks:**
- Add /api/health endpoint
- Monitor job queue status
- Monitor API usage
- Monitor storage
- Report errors

**Security:**
- Ensure API keys never exposed to frontend
- Protect OAuth credentials
- Add authentication for VPS endpoints
- Validate uploaded documents
- Handle file size limits

**Testing:**
- Verify VPS deployment works
- Verify health checks report correctly
- Verify security measures work

### ✓ Step 9: Phase 10: Testing & Integration
Comprehensive testing of all modules, integration tests, regression tests, and bug fixes.

**Unit Tests:**
- Create `tests/` directory
- Test database operations
- Test job queue
- Test API manager
- Test provider adapters
- Test document extraction
- Test character detection
- Test storyboard generation
- Test curriculum generation
- Test automation settings

**Integration Tests:**
- Test full Shorts pipeline (regression)
- Test Long Video Studio end-to-end with mock providers
- Test Language Learning Studio end-to-end with mock providers
- Test cross-module workflows
- Test job queue with failures and retries
- Test resume after restart

**Regression Tests:**
- Verify existing Shorts pipeline still works
- Verify existing YouTube upload still works
- Verify existing dashboard still works
- Verify existing API endpoints still work

**Bug Fixes:**
- Fix any issues found during testing
- Improve error handling
- Add missing validation
- Optimize performance

**Documentation:**
- Update README.md with new features
- Add PROJECT_PROGRESS.md with development log
- Add inline code comments
- Document API endpoints