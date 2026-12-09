---
sessionId: session-261122-114822-13dw
---

# Requirements

### Overview & Goals
Create a **fully automated AI video creation platform** that generates 3D-style talking character stories. The user selects a niche and video length, then the system automatically generates scripts, creates talking character videos, merges scenes, and publishes to YouTube on a schedule — all without manual intervention after initial setup.

### Key Features
- **Full automation**: Set once, run forever — auto generate, auto publish, auto schedule
- **Niche-based content**: User picks a niche (e.g. "moral stories", "funny animal tales", "fruit adventures"), AI generates unlimited unique content
- **Talking character animation**: Characters (cartoons, fruits, objects) speak with lip-synced animation
- **Script-to-video pipeline**: AI writes script → generates characters → creates scenes → merges video → uploads to YouTube
- **3D/cartoon styles**: User-selectable styles (sticky cartoon, 3D cartoon, clay, pixel art, etc.)
- **Video format choice**: Per-project selection of 9:16 (reels) or 16:9 (normal)
- **Multi-API fallback**: Pollinations + HuggingFace free tier + local open-source models + VPS offload
- **Scene management**: Generate, preview, retry, and merge scenes with progress tracking
- **YouTube automation**: Auto upload, auto schedule, auto generate titles/descriptions/tags
- **Web dashboard**: Monitor progress, manage projects, configure automation settings

### Scope
**In Scope:**
- New FastAPI backend (independent from existing ai-story-shorts project)
- Automated content pipeline: niche → script → characters → scenes → video → YouTube
- Scheduled generation and publishing (cron-like background jobs)
- Script generation via AI (Pollinations, HuggingFace, Gemini free tier)
- Character image generation (Pollinations images, user-selectable styles)
- Voice synthesis (Edge-TTS, free, unlimited)
- Talking head animation (HuggingFace Spaces: SadTalker, Wav2Lip, KDTalker)
- Scene assembly and video merging (FFmpeg)
- Web dashboard for monitoring and configuration
- YouTube auto-upload with scheduling
- SQLite database for persistence
- VPS deployment for cloud execution when Mac is off
- Multi-provider fallback with retry logic

**Out of Scope:**
- Modifying the existing AI Story Shorts project
- Paid API integrations
- Real-time streaming
- Multi-language curriculum (separate project)

### User Stories
1. As a creator, I want to select a niche and video length so the system automatically generates unique content.
2. As a creator, I want the system to run automatically every day without my Mac being on.
3. As a creator, I want to choose the character style (cartoon, 3D, etc.) so my videos have a consistent look.
4. As a creator, I want to generate reels or normal videos so I can publish to different platforms.
5. As a creator, I want to preview individual scenes before merging so I can ensure quality.
6. As a creator, I want the system to retry failed scenes automatically so I don't lose progress.
7. As a creator, I want videos uploaded to YouTube automatically on a schedule.
8. As a creator, I want to monitor everything from a web dashboard.

### Technical Constraints
- **Free APIs only**: Pollinations (unlimited free images), HuggingFace free tier (talking head models), Edge-TTS (unlimited free voice)
- **Multi-provider fallback**: If one API is rate-limited, switch to another automatically
- **No hardcoded credentials**: All API keys in config files
- **Cloud execution**: Support running on a VPS when the Mac is off
- **Local development**: PyCharm workflow must work
- **Full automation**: Once configured, system runs independently without manual intervention

# Technical Design

### Current Implementation (Reference)
The existing AI Story Shorts project provides a reference architecture:
- **FastAPI backend** (`app/server.py`): Web dashboard + API endpoints
- **Modular providers** (`app/providers/`): Base classes for TextProvider, ImageProvider, VoiceProvider, VideoProvider
- **Pipeline** (`app/pipeline.py`): End-to-end video generation (script → voice → image → FFmpeg render)
- **SQLite database** (`app/db.py`, `app/migrations/`): Schema migrations, projects, scenes, assets
- **Data models** (`app/models.py`): Project, Scene, Asset entities
- **YouTube integration** (`app/youtube.py`): Upload and scheduling
- **FFmpeg rendering**: Ken Burns effects, captions, audio sync

### Architecture Plan
The new project mirrors the existing AI Story Shorts architecture but focuses on **talking characters + full automation**:

```
ai-talking-stories/
├── app/
│   ├── server.py          # FastAPI backend + web dashboard + automation endpoints
│   ├── pipeline.py        # Main generation pipeline (script → characters → scenes → video)
│   ├── scheduler.py       # Background job scheduler for auto generation & publishing
│   ├── db.py              # SQLite database layer
│   ├── models.py          # Data models (Project, Character, Scene, Asset, Schedule)
│   ├── youtube.py         # YouTube upload + auto scheduling integration
│   ├── providers/
│   │   ├── base.py        # Provider base classes
│   │   ├── text.py        # Text generation (Pollinations, HuggingFace, Gemini free)
│   │   ├── image.py       # Image generation (Pollinations, HuggingFace)
│   │   ├── voice.py       # Voice synthesis (Edge-TTS, Pollinations TTS)
│   │   ├── video.py       # Talking head animation (HuggingFace Spaces)
│   │   └── vps_proxy.py   # Proxy providers for VPS offloading
│   ├── migrations/
│   │   └── 001_initial.sql # Database schema
│   ├── static/            # Web dashboard frontend
│   ├── data/              # SQLite database file
│   └── output/            # Generated videos and assets
├── vps/
│   ├── deploy.sh          # VPS deployment script
│   └── README.md          # VPS deployment instructions
├── requirements.txt       # Python dependencies
├── start_server.sh        # Server startup script
├── panel.html             # Dashboard launcher
└── README.md              # Project documentation
```

### Key Technical Decisions

**1. Full Automation Pipeline**
- User selects niche, style, video length, and schedule
- System auto-generates unique scripts daily from the niche
- Pipeline runs: niche → script → characters → scenes → talking head videos → merge → YouTube upload
- Background scheduler triggers generation at configured times
- No manual intervention needed after initial setup

**2. Niche-Based Content Generation**
- User defines a niche (e.g., "moral stories for kids", "funny animal tales", "fruit adventures")
- AI generates unique story ideas from the niche, avoiding duplicates
- Each story gets unique characters, dialogue, and visual prompts
- Track published stories to prevent repetition

**3. Talking Head Animation Pipeline**
- **Primary**: HuggingFace Spaces (SadTalker, Wav2Lip, KDTalker) via API
- **Fallback**: Pollinations video generation (if available)
- **Local**: AnimateDiff/Stable Video Diffusion if GPU available
- Flow: Character image + voice audio → talking head video

**4. Multi-Provider API Strategy**
- **Text generation**: Pollinations (free, unlimited) → HuggingFace Inference API → Gemini free tier
- **Image generation**: Pollinations (free, unlimited Flux images) → HuggingFace
- **Voice synthesis**: Edge-TTS (free, unlimited) → Pollinations TTS
- **Video animation**: HuggingFace Spaces (SadTalker/Wav2Lip) → Pollinations video
- **VPS offload**: Forward requests to VPS when local machine is slow or offline
- Automatic fallback: if one provider fails or is rate-limited, try the next with exponential backoff

**5. Character Consistency**
- Generate character reference images first
- Save character descriptions and reference images
- Reuse reference images for all scenes with the same character
- Use consistent prompts and seeds for image generation

**6. Video Format**
- User selects per project: 9:16 (reels) or 16:9 (normal)
- Default resolution: 1080p, 30 FPS
- FFmpeg handles aspect ratio and resolution

**7. Scene Management**
- Each scene: dialogue/narration → voice audio → character image → talking head video
- Scenes can be generated independently
- Failed scenes can be retried automatically
- Progress saved to database after each scene
- Resume interrupted projects from last successful scene

**8. YouTube Automation**
- Auto-generate title, description, tags, and thumbnail
- Auto-upload on schedule or immediately after generation
- Support private, unlisted, and public visibility
- Track upload status and YouTube video ID
- Never upload unfinished or failed videos

### Database Schema
Key tables:
- **projects**: niche, type, status, title, config (JSON: style, format, video_length, schedule), auto_publish flag
- **characters**: name, description, voice_profile, reference_image_path, traits
- **scenes**: scene_number, dialogue, narration, characters (JSON), visual_prompt, status, duration
- **generated_assets**: scene_id, asset_type (image/audio/video), file_path, status, provider
- **final_videos**: project_id, file_path, duration, youtube_video_id, upload_status
- **schedules**: project_id, cron_expression, next_run, last_run, status, auto_generate, auto_publish
- **jobs**: type, status, payload, result, created_at, started_at, completed_at, error_message
- **published_stories**: title, story_hash, youtube_video_id, published_at (prevent duplicates)

### Provider Architecture
Following the existing project's pattern:
- Base classes define interfaces (TextProvider, ImageProvider, VoiceProvider, VideoProvider)
- Each provider implements the interface
- Factory functions create providers by name
- Configurable via project settings

### Free API Options
**Text Generation:**
- Pollinations: free, unlimited, supports Llama/Mistral/Gemini
- HuggingFace Inference API: free tier, various models
- Gemini free tier: limited but high quality

**Image Generation:**
- Pollinations: free, unlimited Flux images
- HuggingFace: free tier, Stable Diffusion models

**Voice Synthesis:**
- Edge-TTS: free, unlimited, high quality
- Pollinations TTS: free, OpenAI-compatible voices

**Talking Head Animation:**
- HuggingFace Spaces: SadTalker, Wav2Lip, KDTalker (free, queue-based)
- Pollinations video: free tier, limited

### Risks & Mitigations
1. **HuggingFace Spaces queue times**: Free spaces can have long queues. Mitigation: use multiple spaces, implement retry with backoff, allow manual retry.
2. **Character consistency**: AI image generation may not produce identical characters. Mitigation: use reference images, consistent prompts, and seeds.
3. **API rate limits**: Free APIs have limits. Mitigation: multi-provider fallback, queue management, retry logic.
4. **Video quality**: Free models may produce lower quality. Mitigation: allow manual replacement of scenes, post-processing with FFmpeg.

# Testing

### Validation Approach
- Test each provider independently (text, image, voice, video)
- Test the full pipeline end-to-end with a simple script
- Test multi-provider fallback when one provider fails
- Test scene retry and resume functionality
- Test YouTube upload integration

### Key Scenarios
1. **Script generation**: User enters a story idea → AI generates a script with scenes and characters
2. **Character creation**: AI generates character images and saves reference images
3. **Scene generation**: For each scene, generate voice audio, then talking head video
4. **Video merging**: Merge all scenes into a final video with transitions
5. **YouTube upload**: Upload the final video to YouTube

### Edge Cases
- **API rate limiting**: Test fallback to alternative providers
- **Failed scene generation**: Test retry logic and manual retry
- **Missing character images**: Test regeneration of character references
- **Long scripts**: Test handling of 50+ scenes
- **Interrupted generation**: Test resume from last successful scene

### Test Changes
- Unit tests for each provider
- Integration tests for the pipeline
- End-to-end tests for the full workflow
- Mock tests for API calls (to avoid rate limits during testing)

# Delivery Steps

### ✓ Step 1: Set up project structure and database
Create the new project directory, initialize the FastAPI backend, and set up the SQLite database with migrations.
- Create `/Users/macbookuser/Downloads/ai-talking-stories/` directory
- Copy and adapt `db.py`, `models.py`, and migration files from the existing project
- Update database schema for talking characters (add characters table, update scenes for dialogue)
- Create `requirements.txt` with dependencies (FastAPI, uvicorn, edge-tts, pillow, ffmpeg-python, requests)
- Set up project structure: `app/`, `app/providers/`, `app/static/`, `app/migrations/`, `app/data/`, `app/output/`
- **Status**: Done. Database has 9 tables, project structure is complete.

### ✓ Step 2: Implement provider adapters
Create modular provider adapters for text, image, voice, and video generation with multi-provider fallback.
- `providers/base.py`: Base classes (TextProvider, ImageProvider, VoiceProvider, VideoProvider)
- `providers/text.py`: PollinationsTextProvider, HuggingFaceTextProvider, GeminiTextProvider (free tier)
- `providers/image.py`: PollinationsImageProvider (Flux, free), HuggingFaceImageProvider
- `providers/voice.py`: EdgeTTSProvider (free), PollinationsTTSProvider
- `providers/video.py`: SadTalkerProvider (HuggingFace Space), Wav2LipProvider, KDTalkerProvider
- `providers/vps_proxy.py`: Proxy providers for VPS offloading
- Implement factory functions and provider selection logic
- Add retry and fallback logic for API failures
- **Status**: Done. All provider files created with retry logic.

### ✓ Step 3: Fix the generation pipeline
The pipeline code has been fixed to work end-to-end with proper fallback chain.
- **Root cause found**: Pollinations text API changed — old POST format (`prompt` key) returns 400, new format uses `messages` array. Model param `openai/gpt-4o-mini` returns 404 on free tier.
- **Fixes applied**:
  - `providers/text.py`: PollinationsTextProvider uses `messages` array format, correct free model (`openai-fast`), handles 402 rate limits with 50s wait, handles 404 by retrying without model
  - `providers/text.py`: HuggingFace/Gemini providers improved with 5 retries, exponential backoff, 503 model loading wait
  - `pipeline.py`: `generate_script()` tries all text providers in order until one succeeds
  - `pipeline.py`: `create_characters()` tries all image providers with fallback
  - `pipeline.py`: `_generate_scene_image()` tries all image providers with fallback
  - `pipeline.py`: `_generate_scene_video()` tries all video providers with fallback
  - `pipeline.py`: `run_full_pipeline()` adds auto-retry for failed scenes, better logging, error hints
  - `models.py`: Project model adds `error_message` field
  - `migrations/002_add_error_message.sql`: Migration for existing databases
- **Testing**: Pollinations text provider tested — generates text and JSON successfully after rate limit wait
- **Status**: Done. All provider files compile, text provider tested and working.

### ✓ Step 6: Add automation scheduler and niche system
Build the background job scheduler and niche-based content generation for full automation.
- `scheduler.py`: Background job scheduler (threading-based)
  - Polling-based scheduling for daily/weekly generation
  - Auto-trigger generation for active schedules
  - Auto-publish completed videos to YouTube
  - Track job status via Job model
- Niche-based content generation with duplicate prevention via story_hash
- Database: migration 003_automation.sql (schedules, published_stories tables)
- Models: Schedule, PublishedStory added; Project updated with niche/auto_publish
- Dashboard: new Automation page with scheduler controls, schedule management, published stories
- API endpoints: scheduler status/start/stop, schedules CRUD, story idea generation, published stories
- **Status**: Done. All files compile, scheduler starts on server startup.

### ✓ Step 4: Create web dashboard
Build the web dashboard for project management, generation, and publishing.
- `server.py`: FastAPI backend with API endpoints:
  - POST /api/projects: Create a new project
  - GET /api/projects: List all projects
  - POST /api/projects/{id}/generate: Start generation
  - GET /api/projects/{id}/scenes: Get scene status
  - POST /api/projects/{id}/scenes/{scene_id}/retry: Retry a failed scene
  - POST /api/projects/{id}/merge: Merge scenes into final video
  - POST /api/projects/{id}/upload: Upload to YouTube
- Embedded HTML dashboard (single-page app in server.py)
  - Project creation form (story idea, style, format, characters)
  - Project list with status
  - Scene preview and management
  - Generation progress indicator
  - YouTube upload status
  - Settings page with VPS model toggle
- **Status**: Done. Dashboard loads and API endpoints work.

### ✓ Step 5: Integrate YouTube upload and VPS deployment
YouTube upload integration and VPS deployment scripts are ready.
- `youtube.py`: OAuth2 auth, video upload, thumbnail upload, scheduling
- `vps/deploy.sh`: Full deployment script with systemd service and Nginx reverse proxy
- `vps/README.md`: Deployment instructions
- VPS model toggle in dashboard settings
- Per-project VPS override support
- **Status**: Done. Code is ready, needs actual YouTube OAuth credentials for testing.

### ✓ Step 7: Add auto-publishing and YouTube scheduling
Enable automatic YouTube upload after video generation completes.
- After pipeline completes successfully, auto-upload to YouTube
- Auto-generate YouTube metadata (title, description, tags, thumbnail)
- Support scheduled publishing (upload now, publish later)
- Track upload status and YouTube video ID
- Never upload unfinished or failed videos
- Dashboard: Show auto-publish status, upload history, YouTube links

### ✓ Step 8: End-to-end testing and deployment
Test the full automated pipeline and deploy to VPS.
- Test each provider independently
- Test full pipeline: niche → script → characters → scenes → video → YouTube
- Test scheduler: auto-generate and auto-publish on schedule
- Test retry logic: simulate API failure and verify fallback
- Test duplicate prevention: verify same story isn't generated twice
- Deploy to VPS at aistudio.dhakaexpressbd.net
- Configure HTTPS, systemd service, Nginx reverse proxy
- Verify cloud execution works when Mac is off

### ✓ Step 9: Add missing project files and documentation
Add production-ready files and finalize documentation.
- `.gitignore` file
- `.env.example` template
- `config.json` default settings
- Update `README.md` with full setup instructions
- Add basic unit tests for providers
- Add integration test for pipeline