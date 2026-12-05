-- Migration 001: Initial schema for AI Content Platform
-- Creates all core tables for projects, scenes, jobs, API management, etc.

-- Schema version tracking
CREATE TABLE IF NOT EXISTS schema_migrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL UNIQUE,
    applied_at TEXT NOT NULL
);

-- Core project table
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL DEFAULT 'short',  -- 'short', 'long', 'language'
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending', 'active', 'completed', 'failed', 'paused'
    title TEXT,
    description TEXT,
    config TEXT DEFAULT '{}',  -- JSON configuration
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Stories for long-form content
CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    genre TEXT,
    language TEXT NOT NULL DEFAULT 'en',
    duration_target INTEGER,  -- target duration in seconds
    status TEXT NOT NULL DEFAULT 'draft',  -- 'draft', 'finalized', 'adapted'
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (project_id) REFERENCES projects(id)
);

-- Character bible for consistency
CREATE TABLE IF NOT EXISTS characters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    voice_profile TEXT,  -- JSON voice settings
    reference_image_path TEXT,
    traits TEXT DEFAULT '{}',  -- JSON character traits
    age INTEGER,
    appearance TEXT,
    personality TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (project_id) REFERENCES projects(id)
);

-- Chapters for story organization
CREATE TABLE IF NOT EXISTS chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    story_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    chapter_order INTEGER NOT NULL DEFAULT 0,
    summary TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (story_id) REFERENCES stories(id)
);

-- Scenes for video breakdown
CREATE TABLE IF NOT EXISTS scenes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chapter_id INTEGER,
    story_id INTEGER,
    scene_number INTEGER NOT NULL DEFAULT 0,
    dialogue TEXT,
    narration TEXT,
    characters TEXT DEFAULT '[]',  -- JSON array of character IDs
    location TEXT,
    visual_prompt TEXT,
    audio_requirements TEXT,
    estimated_duration REAL,  -- in seconds
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending', 'processing', 'completed', 'failed', 'waiting'
    previous_scene_id INTEGER,
    next_scene_id INTEGER,
    generation_prompt TEXT DEFAULT '{}',  -- JSON generation parameters
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (chapter_id) REFERENCES chapters(id),
    FOREIGN KEY (story_id) REFERENCES stories(id),
    FOREIGN KEY (previous_scene_id) REFERENCES scenes(id),
    FOREIGN KEY (next_scene_id) REFERENCES scenes(id)
);

-- Generated assets (images, audio, video clips)
CREATE TABLE IF NOT EXISTS generated_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scene_id INTEGER,
    asset_type TEXT NOT NULL,  -- 'image', 'video', 'audio', 'music', 'sfx'
    file_path TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending', 'processing', 'completed', 'failed'
    provider TEXT,
    metadata TEXT DEFAULT '{}',  -- JSON metadata
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (scene_id) REFERENCES scenes(id)
);

-- Final rendered videos
CREATE TABLE IF NOT EXISTS final_videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    file_path TEXT NOT NULL,
    duration REAL,  -- in seconds
    thumbnail_path TEXT,
    metadata TEXT DEFAULT '{}',  -- JSON metadata
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending', 'rendering', 'completed', 'failed', 'uploaded'
    youtube_video_id TEXT,
    youtube_upload_status TEXT,  -- 'pending', 'uploading', 'completed', 'failed', 'scheduled'
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (project_id) REFERENCES projects(id)
);

-- Language learning courses
CREATE TABLE IF NOT EXISTS language_courses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_language TEXT NOT NULL,
    explanation_language TEXT NOT NULL DEFAULT 'en',
    start_level TEXT NOT NULL DEFAULT 'A1',  -- CEFR level
    target_level TEXT NOT NULL DEFAULT 'A2',
    duration_days INTEGER NOT NULL DEFAULT 100,
    shorts_per_day INTEGER NOT NULL DEFAULT 5,
    channel_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending', 'active', 'completed', 'paused'
    config TEXT DEFAULT '{}',  -- JSON configuration
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (channel_id) REFERENCES youtube_channels(id)
);

-- Daily lessons for language courses
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL,
    day_number INTEGER NOT NULL,
    video_number INTEGER NOT NULL DEFAULT 1,
    topic TEXT NOT NULL,
    category TEXT,  -- 'vocabulary', 'grammar', 'pronunciation', etc.
    script TEXT,
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending', 'processing', 'completed', 'failed'
    published INTEGER NOT NULL DEFAULT 0,
    youtube_video_id TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (course_id) REFERENCES language_courses(id)
);

-- YouTube channel management
CREATE TABLE IF NOT EXISTS youtube_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    channel_id TEXT NOT NULL UNIQUE,
    token_file TEXT,
    category TEXT,
    language TEXT NOT NULL DEFAULT 'en',
    linked_module TEXT,  -- 'shorts', 'long_video', 'language'
    daily_target INTEGER DEFAULT 3,
    schedule TEXT,  -- JSON schedule configuration
    privacy TEXT NOT NULL DEFAULT 'public',  -- 'public', 'private', 'unlisted'
    playlist_id TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- API key management
CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    model TEXT DEFAULT '',
    key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT 'default',
    free_only INTEGER NOT NULL DEFAULT 1,  -- 1 = free only, 0 = paid allowed
    daily_limit INTEGER DEFAULT 0,  -- 0 = unlimited
    daily_used INTEGER NOT NULL DEFAULT 0,
    rate_limit REAL,  -- requests per second
    reset_time TEXT,  -- ISO timestamp when quota resets
    failed_requests INTEGER NOT NULL DEFAULT 0,
    last_used TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- API usage tracking
CREATE TABLE IF NOT EXISTS api_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT DEFAULT '',
    key_id INTEGER,
    ok INTEGER NOT NULL DEFAULT 0,
    error INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    cost_estimate REAL NOT NULL DEFAULT 0.0,
    FOREIGN KEY (key_id) REFERENCES api_keys(id)
);

-- Job queue
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    job_type TEXT NOT NULL,  -- 'generate_scene', 'render_video', 'upload', 'generate_lesson', etc.
    scene_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending', 'processing', 'completed', 'failed', 'waiting_for_reset'
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    error TEXT,
    queued_at TEXT NOT NULL DEFAULT (datetime('now')),
    started_at TEXT,
    completed_at TEXT,
    next_retry TEXT,
    progress REAL DEFAULT 0.0,  -- 0.0 to 100.0
    metadata TEXT DEFAULT '{}',  -- JSON job-specific data
    FOREIGN KEY (project_id) REFERENCES projects(id),
    FOREIGN KEY (scene_id) REFERENCES scenes(id)
);

-- Schedules for automated tasks
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    module TEXT NOT NULL,  -- 'shorts', 'long_video', 'language'
    channel_id INTEGER,
    cron_expression TEXT NOT NULL,
    next_run TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (channel_id) REFERENCES youtube_channels(id)
);

-- Logs and error reporting
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL DEFAULT (datetime('now')),
    level TEXT NOT NULL DEFAULT 'INFO',  -- 'DEBUG', 'INFO', 'WARNING', 'ERROR'
    module TEXT,
    message TEXT NOT NULL,
    error TEXT
);

-- Automation settings
CREATE TABLE IF NOT EXISTS automation_settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    setting_key TEXT NOT NULL UNIQUE,
    setting_value TEXT NOT NULL DEFAULT '1',  -- '1' = ON, '0' = OFF
    description TEXT
);

-- Insert default automation settings
INSERT OR IGNORE INTO automation_settings (setting_key, setting_value, description) VALUES
('auto_topic_generation', '1', 'Automatic topic generation'),
('auto_story_writing', '1', 'Automatic story writing'),
('auto_document_processing', '1', 'Automatic document processing'),
('auto_character_creation', '1', 'Automatic character creation'),
('auto_scene_breakdown', '1', 'Automatic scene breakdown'),
('auto_video_generation', '1', 'Automatic video generation'),
('auto_narration', '1', 'Automatic narration'),
('auto_subtitles', '1', 'Automatic subtitles'),
('auto_editing', '1', 'Automatic editing'),
('auto_rendering', '1', 'Automatic rendering'),
('auto_title_generation', '1', 'Automatic title generation'),
('auto_description_generation', '1', 'Automatic description generation'),
('auto_thumbnail_generation', '1', 'Automatic thumbnail generation'),
('auto_youtube_upload', '1', 'Automatic YouTube upload'),
('auto_scheduling', '1', 'Automatic scheduling'),
('require_story_approval', '0', 'Require story approval before proceeding'),
('require_character_approval', '0', 'Require character approval before proceeding'),
('require_storyboard_approval', '0', 'Require storyboard approval before proceeding'),
('require_scene_approval', '0', 'Require scene approval before proceeding'),
('require_video_approval', '0', 'Require final video approval before upload'),
('require_upload_approval', '0', 'Require YouTube upload approval'),
('free_only_mode', '1', 'Use only free APIs');

-- Create indexes for common queries
CREATE INDEX IF NOT EXISTS idx_projects_type ON projects(type);
CREATE INDEX IF NOT EXISTS idx_projects_status ON projects(status);
CREATE INDEX IF NOT EXISTS idx_stories_project_id ON stories(project_id);
CREATE INDEX IF NOT EXISTS idx_characters_project_id ON characters(project_id);
CREATE INDEX IF NOT EXISTS idx_chapters_story_id ON chapters(story_id);
CREATE INDEX IF NOT EXISTS idx_scenes_story_id ON scenes(story_id);
CREATE INDEX IF NOT EXISTS idx_scenes_chapter_id ON scenes(chapter_id);
CREATE INDEX IF NOT EXISTS idx_scenes_status ON scenes(status);
CREATE INDEX IF NOT EXISTS idx_generated_assets_scene_id ON generated_assets(scene_id);
CREATE INDEX IF NOT EXISTS idx_generated_assets_status ON generated_assets(status);
CREATE INDEX IF NOT EXISTS idx_final_videos_project_id ON final_videos(project_id);
CREATE INDEX IF NOT EXISTS idx_final_videos_status ON final_videos(status);
CREATE INDEX IF NOT EXISTS idx_lessons_course_id ON lessons(course_id);
CREATE INDEX IF NOT EXISTS idx_lessons_status ON lessons(status);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_next_retry ON jobs(next_retry);
CREATE INDEX IF NOT EXISTS idx_api_usage_date ON api_usage(date);
CREATE INDEX IF NOT EXISTS idx_api_usage_provider ON api_usage(provider);
CREATE INDEX IF NOT EXISTS idx_logs_timestamp ON logs(timestamp);
CREATE INDEX IF NOT EXISTS idx_logs_level ON logs(level);
