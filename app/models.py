#!/usr/bin/env python3
"""AI Content Platform — Python data models.

Dataclasses for all entities with helper methods for common database operations.
"""
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional
from pathlib import Path

from db import (
    execute,
    fetch_one,
    fetch_all,
    fetch_all_no_commit,
    insert_and_return_id,
)


# ------------------------------------------------------------------ Project

@dataclass
class Project:
    """Core project entity for all content types."""
    id: Optional[int] = None
    type: str = "short"  # 'short', 'long', 'language'
    status: str = "pending"  # 'pending', 'active', 'completed', 'failed', 'paused'
    title: Optional[str] = None
    description: Optional[str] = None
    config: Dict[str, Any] = field(default_factory=dict)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "status": self.status,
            "title": self.title,
            "description": self.description,
            "config": self.config,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Project":
        config = row.get("config", "{}")
        if isinstance(config, str):
            config = json.loads(config)
        return cls(
            id=row.get("id"),
            type=row.get("type", "short"),
            status=row.get("status", "pending"),
            title=row.get("title"),
            description=row.get("description"),
            config=config,
            created_at=row.get("created_at"),
            updated_at=row.get("updated_at"),
        )

    def save(self) -> int:
        """Save project to database. Returns project ID."""
        if self.id is None:
            pid = insert_and_return_id(
                """
                INSERT INTO projects (type, status, title, description, config, created_at, updated_at)
                VALUES (:type, :status, :title, :description, :config, :created_at, :updated_at)
                """,
                {
                    "type": self.type,
                    "status": self.status,
                    "title": self.title,
                    "description": self.description,
                    "config": json.dumps(self.config),
                    "created_at": self.created_at or datetime.now().isoformat(),
                    "updated_at": datetime.now().isoformat(),
                }
            )
            self.id = pid
        else:
            execute(
                """
                UPDATE projects SET type=:type, status=:status, title=:title,
                    description=:description, config=:config, updated_at=:updated_at
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "type": self.type,
                    "status": self.status,
                    "title": self.title,
                    "description": self.description,
                    "config": json.dumps(self.config),
                    "updated_at": datetime.now().isoformat(),
                }
            )
        return self.id

    @classmethod
    def get(cls, project_id: int) -> Optional["Project"]:
        """Get project by ID."""
        row = fetch_one("SELECT * FROM projects WHERE id = :id", {"id": project_id})
        return cls.from_row(row) if row else None

    @classmethod
    def list_all(cls, project_type: Optional[str] = None, status: Optional[str] = None) -> List["Project"]:
        """List all projects with optional filters."""
        query = "SELECT * FROM projects WHERE 1=1"
        params = {}
        if project_type:
            query += " AND type = :type"
            params["type"] = project_type
        if status:
            query += " AND status = :status"
            params["status"] = status
        query += " ORDER BY created_at DESC"
        rows = fetch_all_no_commit(query, params)
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ Story

@dataclass
class Story:
    """Story content for long-form videos."""
    id: Optional[int] = None
    project_id: int = 0
    content: str = ""
    genre: Optional[str] = None
    language: str = "en"
    duration_target: Optional[int] = None
    status: str = "draft"
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "content": self.content,
            "genre": self.genre,
            "language": self.language,
            "duration_target": self.duration_target,
            "status": self.status,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Story":
        return cls(
            id=row.get("id"),
            project_id=row.get("project_id", 0),
            content=row.get("content", ""),
            genre=row.get("genre"),
            language=row.get("language", "en"),
            duration_target=row.get("duration_target"),
            status=row.get("status", "draft"),
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            sid = insert_and_return_id(
                """
                INSERT INTO stories (project_id, content, genre, language, duration_target, status)
                VALUES (:project_id, :content, :genre, :language, :duration_target, :status)
                """,
                {
                    "project_id": self.project_id,
                    "content": self.content,
                    "genre": self.genre,
                    "language": self.language,
                    "duration_target": self.duration_target,
                    "status": self.status,
                }
            )
            self.id = sid
        else:
            execute(
                """
                UPDATE stories SET content=:content, genre=:genre, language=:language,
                    duration_target=:duration_target, status=:status
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "content": self.content,
                    "genre": self.genre,
                    "language": self.language,
                    "duration_target": self.duration_target,
                    "status": self.status,
                }
            )
        return self.id

    @classmethod
    def get(cls, story_id: int) -> Optional["Story"]:
        row = fetch_one("SELECT * FROM stories WHERE id = :id", {"id": story_id})
        return cls.from_row(row) if row else None

    @classmethod
    def get_by_project(cls, project_id: int) -> Optional["Story"]:
        row = fetch_one("SELECT * FROM stories WHERE project_id = :project_id", {"project_id": project_id})
        return cls.from_row(row) if row else None


# ------------------------------------------------------------------ Character

@dataclass
class Character:
    """Character profile for consistency across scenes."""
    id: Optional[int] = None
    project_id: int = 0
    name: str = ""
    description: Optional[str] = None
    voice_profile: Optional[Dict[str, Any]] = None
    reference_image_path: Optional[str] = None
    traits: Dict[str, Any] = field(default_factory=dict)
    age: Optional[int] = None
    appearance: Optional[str] = None
    personality: Optional[str] = None
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "name": self.name,
            "description": self.description,
            "voice_profile": self.voice_profile,
            "reference_image_path": self.reference_image_path,
            "traits": self.traits,
            "age": self.age,
            "appearance": self.appearance,
            "personality": self.personality,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Character":
        voice_profile = row.get("voice_profile")
        if isinstance(voice_profile, str):
            voice_profile = json.loads(voice_profile) if voice_profile else None
        traits = row.get("traits", "{}")
        if isinstance(traits, str):
            traits = json.loads(traits)
        return cls(
            id=row.get("id"),
            project_id=row.get("project_id", 0),
            name=row.get("name", ""),
            description=row.get("description"),
            voice_profile=voice_profile,
            reference_image_path=row.get("reference_image_path"),
            traits=traits,
            age=row.get("age"),
            appearance=row.get("appearance"),
            personality=row.get("personality"),
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            cid = insert_and_return_id(
                """
                INSERT INTO characters (project_id, name, description, voice_profile,
                    reference_image_path, traits, age, appearance, personality)
                VALUES (:project_id, :name, :description, :voice_profile,
                    :reference_image_path, :traits, :age, :appearance, :personality)
                """,
                {
                    "project_id": self.project_id,
                    "name": self.name,
                    "description": self.description,
                    "voice_profile": json.dumps(self.voice_profile) if self.voice_profile else None,
                    "reference_image_path": self.reference_image_path,
                    "traits": json.dumps(self.traits),
                    "age": self.age,
                    "appearance": self.appearance,
                    "personality": self.personality,
                }
            )
            self.id = cid
        else:
            execute(
                """
                UPDATE characters SET name=:name, description=:description, voice_profile=:voice_profile,
                    reference_image_path=:reference_image_path, traits=:traits,
                    age=:age, appearance=:appearance, personality=:personality
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "name": self.name,
                    "description": self.description,
                    "voice_profile": json.dumps(self.voice_profile) if self.voice_profile else None,
                    "reference_image_path": self.reference_image_path,
                    "traits": json.dumps(self.traits),
                    "age": self.age,
                    "appearance": self.appearance,
                    "personality": self.personality,
                }
            )
        return self.id

    @classmethod
    def get(cls, char_id: int) -> Optional["Character"]:
        row = fetch_one("SELECT * FROM characters WHERE id = :id", {"id": char_id})
        return cls.from_row(row) if row else None

    @classmethod
    def list_by_project(cls, project_id: int) -> List["Character"]:
        rows = fetch_all_no_commit(
            "SELECT * FROM characters WHERE project_id = :project_id ORDER BY id",
            {"project_id": project_id}
        )
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ Chapter

@dataclass
class Chapter:
    """Chapter within a story."""
    id: Optional[int] = None
    story_id: int = 0
    title: str = ""
    chapter_order: int = 0
    summary: Optional[str] = None
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "story_id": self.story_id,
            "title": self.title,
            "chapter_order": self.chapter_order,
            "summary": self.summary,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Chapter":
        return cls(
            id=row.get("id"),
            story_id=row.get("story_id", 0),
            title=row.get("title", ""),
            chapter_order=row.get("chapter_order", 0),
            summary=row.get("summary"),
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            cid = insert_and_return_id(
                """
                INSERT INTO chapters (story_id, title, chapter_order, summary)
                VALUES (:story_id, :title, :chapter_order, :summary)
                """,
                {
                    "story_id": self.story_id,
                    "title": self.title,
                    "chapter_order": self.chapter_order,
                    "summary": self.summary,
                }
            )
            self.id = cid
        else:
            execute(
                """
                UPDATE chapters SET title=:title, chapter_order=:chapter_order, summary=:summary
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "title": self.title,
                    "chapter_order": self.chapter_order,
                    "summary": self.summary,
                }
            )
        return self.id

    @classmethod
    def list_by_story(cls, story_id: int) -> List["Chapter"]:
        rows = fetch_all_no_commit(
            "SELECT * FROM chapters WHERE story_id = :story_id ORDER BY chapter_order",
            {"story_id": story_id}
        )
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ Scene

@dataclass
class Scene:
    """Scene within a story/chapter."""
    id: Optional[int] = None
    chapter_id: Optional[int] = None
    story_id: Optional[int] = None
    scene_number: int = 0
    dialogue: Optional[str] = None
    narration: Optional[str] = None
    characters: List[int] = field(default_factory=list)
    location: Optional[str] = None
    visual_prompt: Optional[str] = None
    audio_requirements: Optional[str] = None
    estimated_duration: Optional[float] = None
    status: str = "pending"
    previous_scene_id: Optional[int] = None
    next_scene_id: Optional[int] = None
    generation_prompt: Dict[str, Any] = field(default_factory=dict)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "chapter_id": self.chapter_id,
            "story_id": self.story_id,
            "scene_number": self.scene_number,
            "dialogue": self.dialogue,
            "narration": self.narration,
            "characters": self.characters,
            "location": self.location,
            "visual_prompt": self.visual_prompt,
            "audio_requirements": self.audio_requirements,
            "estimated_duration": self.estimated_duration,
            "status": self.status,
            "previous_scene_id": self.previous_scene_id,
            "next_scene_id": self.next_scene_id,
            "generation_prompt": self.generation_prompt,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Scene":
        characters = row.get("characters", "[]")
        if isinstance(characters, str):
            characters = json.loads(characters)
        generation_prompt = row.get("generation_prompt", "{}")
        if isinstance(generation_prompt, str):
            generation_prompt = json.loads(generation_prompt)
        return cls(
            id=row.get("id"),
            chapter_id=row.get("chapter_id"),
            story_id=row.get("story_id"),
            scene_number=row.get("scene_number", 0),
            dialogue=row.get("dialogue"),
            narration=row.get("narration"),
            characters=characters,
            location=row.get("location"),
            visual_prompt=row.get("visual_prompt"),
            audio_requirements=row.get("audio_requirements"),
            estimated_duration=row.get("estimated_duration"),
            status=row.get("status", "pending"),
            previous_scene_id=row.get("previous_scene_id"),
            next_scene_id=row.get("next_scene_id"),
            generation_prompt=generation_prompt,
            created_at=row.get("created_at"),
            updated_at=row.get("updated_at"),
        )

    def save(self) -> int:
        if self.id is None:
            sid = insert_and_return_id(
                """
                INSERT INTO scenes (chapter_id, story_id, scene_number, dialogue, narration,
                    characters, location, visual_prompt, audio_requirements, estimated_duration,
                    status, previous_scene_id, next_scene_id, generation_prompt)
                VALUES (:chapter_id, :story_id, :scene_number, :dialogue, :narration,
                    :characters, :location, :visual_prompt, :audio_requirements, :estimated_duration,
                    :status, :previous_scene_id, :next_scene_id, :generation_prompt)
                """,
                {
                    "chapter_id": self.chapter_id,
                    "story_id": self.story_id,
                    "scene_number": self.scene_number,
                    "dialogue": self.dialogue,
                    "narration": self.narration,
                    "characters": json.dumps(self.characters),
                    "location": self.location,
                    "visual_prompt": self.visual_prompt,
                    "audio_requirements": self.audio_requirements,
                    "estimated_duration": self.estimated_duration,
                    "status": self.status,
                    "previous_scene_id": self.previous_scene_id,
                    "next_scene_id": self.next_scene_id,
                    "generation_prompt": json.dumps(self.generation_prompt),
                }
            )
            self.id = sid
        else:
            execute(
                """
                UPDATE scenes SET chapter_id=:chapter_id, story_id=:story_id, scene_number=:scene_number,
                    dialogue=:dialogue, narration=:narration, characters=:characters,
                    location=:location, visual_prompt=:visual_prompt, audio_requirements=:audio_requirements,
                    estimated_duration=:estimated_duration, status=:status,
                    previous_scene_id=:previous_scene_id, next_scene_id=:next_scene_id,
                    generation_prompt=:generation_prompt, updated_at=:updated_at
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "chapter_id": self.chapter_id,
                    "story_id": self.story_id,
                    "scene_number": self.scene_number,
                    "dialogue": self.dialogue,
                    "narration": self.narration,
                    "characters": json.dumps(self.characters),
                    "location": self.location,
                    "visual_prompt": self.visual_prompt,
                    "audio_requirements": self.audio_requirements,
                    "estimated_duration": self.estimated_duration,
                    "status": self.status,
                    "previous_scene_id": self.previous_scene_id,
                    "next_scene_id": self.next_scene_id,
                    "generation_prompt": json.dumps(self.generation_prompt),
                    "updated_at": datetime.now().isoformat(),
                }
            )
        return self.id

    @classmethod
    def get(cls, scene_id: int) -> Optional["Scene"]:
        row = fetch_one("SELECT * FROM scenes WHERE id = :id", {"id": scene_id})
        return cls.from_row(row) if row else None

    @classmethod
    def list_by_story(cls, story_id: int) -> List["Scene"]:
        rows = fetch_all_no_commit(
            "SELECT * FROM scenes WHERE story_id = :story_id ORDER BY scene_number",
            {"story_id": story_id}
        )
        return [cls.from_row(row) for row in rows]

    @classmethod
    def list_pending(cls) -> List["Scene"]:
        rows = fetch_all_no_commit(
            "SELECT * FROM scenes WHERE status IN ('pending', 'failed') ORDER BY scene_number"
        )
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ GeneratedAsset

@dataclass
class GeneratedAsset:
    """Generated asset (image, audio, video clip)."""
    id: Optional[int] = None
    scene_id: Optional[int] = None
    asset_type: str = ""
    file_path: str = ""
    status: str = "pending"
    provider: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "scene_id": self.scene_id,
            "asset_type": self.asset_type,
            "file_path": self.file_path,
            "status": self.status,
            "provider": self.provider,
            "metadata": self.metadata,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "GeneratedAsset":
        metadata = row.get("metadata", "{}")
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        return cls(
            id=row.get("id"),
            scene_id=row.get("scene_id"),
            asset_type=row.get("asset_type", ""),
            file_path=row.get("file_path", ""),
            status=row.get("status", "pending"),
            provider=row.get("provider"),
            metadata=metadata,
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            aid = insert_and_return_id(
                """
                INSERT INTO generated_assets (scene_id, asset_type, file_path, status, provider, metadata)
                VALUES (:scene_id, :asset_type, :file_path, :status, :provider, :metadata)
                """,
                {
                    "scene_id": self.scene_id,
                    "asset_type": self.asset_type,
                    "file_path": self.file_path,
                    "status": self.status,
                    "provider": self.provider,
                    "metadata": json.dumps(self.metadata),
                }
            )
            self.id = aid
        else:
            execute(
                """
                UPDATE generated_assets SET asset_type=:asset_type, file_path=:file_path,
                    status=:status, provider=:provider, metadata=:metadata
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "asset_type": self.asset_type,
                    "file_path": self.file_path,
                    "status": self.status,
                    "provider": self.provider,
                    "metadata": json.dumps(self.metadata),
                }
            )
        return self.id

    @classmethod
    def list_by_scene(cls, scene_id: int) -> List["GeneratedAsset"]:
        rows = fetch_all_no_commit(
            "SELECT * FROM generated_assets WHERE scene_id = :scene_id",
            {"scene_id": scene_id}
        )
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ FinalVideo

@dataclass
class FinalVideo:
    """Final rendered video."""
    id: Optional[int] = None
    project_id: Optional[int] = None
    file_path: str = ""
    duration: Optional[float] = None
    thumbnail_path: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    status: str = "pending"
    youtube_video_id: Optional[str] = None
    youtube_upload_status: Optional[str] = None
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "file_path": self.file_path,
            "duration": self.duration,
            "thumbnail_path": self.thumbnail_path,
            "metadata": self.metadata,
            "status": self.status,
            "youtube_video_id": self.youtube_video_id,
            "youtube_upload_status": self.youtube_upload_status,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "FinalVideo":
        metadata = row.get("metadata", "{}")
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        return cls(
            id=row.get("id"),
            project_id=row.get("project_id"),
            file_path=row.get("file_path", ""),
            duration=row.get("duration"),
            thumbnail_path=row.get("thumbnail_path"),
            metadata=metadata,
            status=row.get("status", "pending"),
            youtube_video_id=row.get("youtube_video_id"),
            youtube_upload_status=row.get("youtube_upload_status"),
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            vid = insert_and_return_id(
                """
                INSERT INTO final_videos (project_id, file_path, duration, thumbnail_path,
                    metadata, status, youtube_video_id, youtube_upload_status)
                VALUES (:project_id, :file_path, :duration, :thumbnail_path,
                    :metadata, :status, :youtube_video_id, :youtube_upload_status)
                """,
                {
                    "project_id": self.project_id,
                    "file_path": self.file_path,
                    "duration": self.duration,
                    "thumbnail_path": self.thumbnail_path,
                    "metadata": json.dumps(self.metadata),
                    "status": self.status,
                    "youtube_video_id": self.youtube_video_id,
                    "youtube_upload_status": self.youtube_upload_status,
                }
            )
            self.id = vid
        else:
            execute(
                """
                UPDATE final_videos SET file_path=:file_path, duration=:duration,
                    thumbnail_path=:thumbnail_path, metadata=:metadata, status=:status,
                    youtube_video_id=:youtube_video_id, youtube_upload_status=:youtube_upload_status
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "file_path": self.file_path,
                    "duration": self.duration,
                    "thumbnail_path": self.thumbnail_path,
                    "metadata": json.dumps(self.metadata),
                    "status": self.status,
                    "youtube_video_id": self.youtube_video_id,
                    "youtube_upload_status": self.youtube_upload_status,
                }
            )
        return self.id

    @classmethod
    def list_all(cls) -> List["FinalVideo"]:
        rows = fetch_all_no_commit("SELECT * FROM final_videos ORDER BY created_at DESC")
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ LanguageCourse

@dataclass
class LanguageCourse:
    """100-day language learning course."""
    id: Optional[int] = None
    target_language: str = ""
    explanation_language: str = "en"
    start_level: str = "A1"
    target_level: str = "A2"
    duration_days: int = 100
    shorts_per_day: int = 5
    channel_id: Optional[int] = None
    status: str = "pending"
    config: Dict[str, Any] = field(default_factory=dict)
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "target_language": self.target_language,
            "explanation_language": self.explanation_language,
            "start_level": self.start_level,
            "target_level": self.target_level,
            "duration_days": self.duration_days,
            "shorts_per_day": self.shorts_per_day,
            "channel_id": self.channel_id,
            "status": self.status,
            "config": self.config,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "LanguageCourse":
        config = row.get("config", "{}")
        if isinstance(config, str):
            config = json.loads(config)
        return cls(
            id=row.get("id"),
            target_language=row.get("target_language", ""),
            explanation_language=row.get("explanation_language", "en"),
            start_level=row.get("start_level", "A1"),
            target_level=row.get("target_level", "A2"),
            duration_days=row.get("duration_days", 100),
            shorts_per_day=row.get("shorts_per_day", 5),
            channel_id=row.get("channel_id"),
            status=row.get("status", "pending"),
            config=config,
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            cid = insert_and_return_id(
                """
                INSERT INTO language_courses (target_language, explanation_language, start_level,
                    target_level, duration_days, shorts_per_day, channel_id, status, config)
                VALUES (:target_language, :explanation_language, :start_level,
                    :target_level, :duration_days, :shorts_per_day, :channel_id, :status, :config)
                """,
                {
                    "target_language": self.target_language,
                    "explanation_language": self.explanation_language,
                    "start_level": self.start_level,
                    "target_level": self.target_level,
                    "duration_days": self.duration_days,
                    "shorts_per_day": self.shorts_per_day,
                    "channel_id": self.channel_id,
                    "status": self.status,
                    "config": json.dumps(self.config),
                }
            )
            self.id = cid
        else:
            execute(
                """
                UPDATE language_courses SET target_language=:target_language,
                    explanation_language=:explanation_language, start_level=:start_level,
                    target_level=:target_level, duration_days=:duration_days,
                    shorts_per_day=:shorts_per_day, channel_id=:channel_id, status=:status,
                    config=:config
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "target_language": self.target_language,
                    "explanation_language": self.explanation_language,
                    "start_level": self.start_level,
                    "target_level": self.target_level,
                    "duration_days": self.duration_days,
                    "shorts_per_day": self.shorts_per_day,
                    "channel_id": self.channel_id,
                    "status": self.status,
                    "config": json.dumps(self.config),
                }
            )
        return self.id

    @classmethod
    def get(cls, course_id: int) -> Optional["LanguageCourse"]:
        row = fetch_one("SELECT * FROM language_courses WHERE id = :id", {"id": course_id})
        return cls.from_row(row) if row else None

    @classmethod
    def list_all(cls) -> List["LanguageCourse"]:
        rows = fetch_all_no_commit("SELECT * FROM language_courses ORDER BY created_at DESC")
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ Lesson

@dataclass
class Lesson:
    """Daily lesson in a language course."""
    id: Optional[int] = None
    course_id: int = 0
    day_number: int = 1
    video_number: int = 1
    topic: str = ""
    category: Optional[str] = None
    script: Optional[str] = None
    status: str = "pending"
    published: bool = False
    youtube_video_id: Optional[str] = None
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "course_id": self.course_id,
            "day_number": self.day_number,
            "video_number": self.video_number,
            "topic": self.topic,
            "category": self.category,
            "script": self.script,
            "status": self.status,
            "published": self.published,
            "youtube_video_id": self.youtube_video_id,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Lesson":
        return cls(
            id=row.get("id"),
            course_id=row.get("course_id", 0),
            day_number=row.get("day_number", 1),
            video_number=row.get("video_number", 1),
            topic=row.get("topic", ""),
            category=row.get("category"),
            script=row.get("script"),
            status=row.get("status", "pending"),
            published=bool(row.get("published", 0)),
            youtube_video_id=row.get("youtube_video_id"),
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            lid = insert_and_return_id(
                """
                INSERT INTO lessons (course_id, day_number, video_number, topic, category,
                    script, status, published)
                VALUES (:course_id, :day_number, :video_number, :topic, :category,
                    :script, :status, :published)
                """,
                {
                    "course_id": self.course_id,
                    "day_number": self.day_number,
                    "video_number": self.video_number,
                    "topic": self.topic,
                    "category": self.category,
                    "script": self.script,
                    "status": self.status,
                    "published": 1 if self.published else 0,
                }
            )
            self.id = lid
        else:
            execute(
                """
                UPDATE lessons SET day_number=:day_number, video_number=:video_number,
                    topic=:topic, category=:category, script=:script, status=:status,
                    published=:published, youtube_video_id=:youtube_video_id
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "day_number": self.day_number,
                    "video_number": self.video_number,
                    "topic": self.topic,
                    "category": self.category,
                    "script": self.script,
                    "status": self.status,
                    "published": 1 if self.published else 0,
                    "youtube_video_id": self.youtube_video_id,
                }
            )
        return self.id

    @classmethod
    def list_by_course(cls, course_id: int) -> List["Lesson"]:
        rows = fetch_all_no_commit(
            "SELECT * FROM lessons WHERE course_id = :course_id ORDER BY day_number, video_number",
            {"course_id": course_id}
        )
        return [cls.from_row(row) for row in rows]

    @classmethod
    def list_by_day(cls, course_id: int, day_number: int) -> List["Lesson"]:
        rows = fetch_all_no_commit(
            "SELECT * FROM lessons WHERE course_id = :course_id AND day_number = :day_number ORDER BY video_number",
            {"course_id": course_id, "day_number": day_number}
        )
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ YouTubeChannel

@dataclass
class YouTubeChannel:
    """YouTube channel configuration."""
    id: Optional[int] = None
    name: str = ""
    channel_id: str = ""
    token_file: Optional[str] = None
    category: Optional[str] = None
    language: str = "en"
    linked_module: Optional[str] = None
    daily_target: int = 3
    schedule: Optional[Dict[str, Any]] = None
    privacy: str = "public"
    playlist_id: Optional[str] = None
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "channel_id": self.channel_id,
            "token_file": self.token_file,
            "category": self.category,
            "language": self.language,
            "linked_module": self.linked_module,
            "daily_target": self.daily_target,
            "schedule": self.schedule,
            "privacy": self.privacy,
            "playlist_id": self.playlist_id,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "YouTubeChannel":
        schedule = row.get("schedule")
        if isinstance(schedule, str):
            schedule = json.loads(schedule) if schedule else None
        return cls(
            id=row.get("id"),
            name=row.get("name", ""),
            channel_id=row.get("channel_id", ""),
            token_file=row.get("token_file"),
            category=row.get("category"),
            language=row.get("language", "en"),
            linked_module=row.get("linked_module"),
            daily_target=row.get("daily_target", 3),
            schedule=schedule,
            privacy=row.get("privacy", "public"),
            playlist_id=row.get("playlist_id"),
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            cid = insert_and_return_id(
                """
                INSERT INTO youtube_channels (name, channel_id, token_file, category, language,
                    linked_module, daily_target, schedule, privacy, playlist_id)
                VALUES (:name, :channel_id, :token_file, :category, :language,
                    :linked_module, :daily_target, :schedule, :privacy, :playlist_id)
                """,
                {
                    "name": self.name,
                    "channel_id": self.channel_id,
                    "token_file": self.token_file,
                    "category": self.category,
                    "language": self.language,
                    "linked_module": self.linked_module,
                    "daily_target": self.daily_target,
                    "schedule": json.dumps(self.schedule) if self.schedule else None,
                    "privacy": self.privacy,
                    "playlist_id": self.playlist_id,
                }
            )
            self.id = cid
        else:
            execute(
                """
                UPDATE youtube_channels SET name=:name, channel_id=:channel_id,
                    token_file=:token_file, category=:category, language=:language,
                    linked_module=:linked_module, daily_target=:daily_target,
                    schedule=:schedule, privacy=:privacy, playlist_id=:playlist_id
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "name": self.name,
                    "channel_id": self.channel_id,
                    "token_file": self.token_file,
                    "category": self.category,
                    "language": self.language,
                    "linked_module": self.linked_module,
                    "daily_target": self.daily_target,
                    "schedule": json.dumps(self.schedule) if self.schedule else None,
                    "privacy": self.privacy,
                    "playlist_id": self.playlist_id,
                }
            )
        return self.id

    @classmethod
    def get(cls, channel_id: int) -> Optional["YouTubeChannel"]:
        row = fetch_one("SELECT * FROM youtube_channels WHERE id = :id", {"id": channel_id})
        return cls.from_row(row) if row else None

    @classmethod
    def list_all(cls) -> List["YouTubeChannel"]:
        rows = fetch_all_no_commit("SELECT * FROM youtube_channels ORDER BY name")
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ APIKey

@dataclass
class APIKey:
    """API key with usage tracking."""
    id: Optional[int] = None
    provider: str = ""
    model: str = ""
    key: str = ""
    label: str = "default"
    free_only: bool = True
    daily_limit: int = 0
    daily_used: int = 0
    rate_limit: Optional[float] = None
    reset_time: Optional[str] = None
    failed_requests: int = 0
    last_used: Optional[str] = None
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "provider": self.provider,
            "model": self.model,
            "key": self.key,
            "label": self.label,
            "free_only": self.free_only,
            "daily_limit": self.daily_limit,
            "daily_used": self.daily_used,
            "rate_limit": self.rate_limit,
            "reset_time": self.reset_time,
            "failed_requests": self.failed_requests,
            "last_used": self.last_used,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "APIKey":
        return cls(
            id=row.get("id"),
            provider=row.get("provider", ""),
            model=row.get("model", ""),
            key=row.get("key", ""),
            label=row.get("label", "default"),
            free_only=bool(row.get("free_only", 1)),
            daily_limit=row.get("daily_limit", 0),
            daily_used=row.get("daily_used", 0),
            rate_limit=row.get("rate_limit"),
            reset_time=row.get("reset_time"),
            failed_requests=row.get("failed_requests", 0),
            last_used=row.get("last_used"),
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            kid = insert_and_return_id(
                """
                INSERT INTO api_keys (provider, model, key, label, free_only, daily_limit,
                    daily_used, rate_limit, reset_time, failed_requests)
                VALUES (:provider, :model, :key, :label, :free_only, :daily_limit,
                    :daily_used, :rate_limit, :reset_time, :failed_requests)
                """,
                {
                    "provider": self.provider,
                    "model": self.model,
                    "key": self.key,
                    "label": self.label,
                    "free_only": 1 if self.free_only else 0,
                    "daily_limit": self.daily_limit,
                    "daily_used": self.daily_used,
                    "rate_limit": self.rate_limit,
                    "reset_time": self.reset_time,
                    "failed_requests": self.failed_requests,
                }
            )
            self.id = kid
        else:
            execute(
                """
                UPDATE api_keys SET provider=:provider, model=:model, key=:key, label=:label,
                    free_only=:free_only, daily_limit=:daily_limit, daily_used=:daily_used,
                    rate_limit=:rate_limit, reset_time=:reset_time, failed_requests=:failed_requests,
                    last_used=:last_used
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "provider": self.provider,
                    "model": self.model,
                    "key": self.key,
                    "label": self.label,
                    "free_only": 1 if self.free_only else 0,
                    "daily_limit": self.daily_limit,
                    "daily_used": self.daily_used,
                    "rate_limit": self.rate_limit,
                    "reset_time": self.reset_time,
                    "failed_requests": self.failed_requests,
                    "last_used": self.last_used,
                }
            )
        return self.id

    @classmethod
    def get(cls, key_id: int) -> Optional["APIKey"]:
        row = fetch_one("SELECT * FROM api_keys WHERE id = :id", {"id": key_id})
        return cls.from_row(row) if row else None

    @classmethod
    def list_all(cls) -> List["APIKey"]:
        rows = fetch_all_no_commit("SELECT * FROM api_keys ORDER BY provider")
        return [cls.from_row(row) for row in rows]

    @classmethod
    def list_by_provider(cls, provider: str) -> List["APIKey"]:
        rows = fetch_all_no_commit(
            "SELECT * FROM api_keys WHERE provider = :provider ORDER BY id",
            {"provider": provider}
        )
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ Job

@dataclass
class Job:
    """Background job in the queue."""
    id: Optional[int] = None
    project_id: Optional[int] = None
    job_type: str = ""
    scene_id: Optional[int] = None
    status: str = "pending"
    retry_count: int = 0
    max_retries: int = 3
    error: Optional[str] = None
    queued_at: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    next_retry: Optional[str] = None
    progress: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "job_type": self.job_type,
            "scene_id": self.scene_id,
            "status": self.status,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
            "error": self.error,
            "queued_at": self.queued_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "next_retry": self.next_retry,
            "progress": self.progress,
            "metadata": self.metadata,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Job":
        metadata = row.get("metadata", "{}")
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        return cls(
            id=row.get("id"),
            project_id=row.get("project_id"),
            job_type=row.get("job_type", ""),
            scene_id=row.get("scene_id"),
            status=row.get("status", "pending"),
            retry_count=row.get("retry_count", 0),
            max_retries=row.get("max_retries", 3),
            error=row.get("error"),
            queued_at=row.get("queued_at"),
            started_at=row.get("started_at"),
            completed_at=row.get("completed_at"),
            next_retry=row.get("next_retry"),
            progress=row.get("progress", 0.0),
            metadata=metadata,
        )

    def save(self) -> int:
        if self.id is None:
            jid = insert_and_return_id(
                """
                INSERT INTO jobs (project_id, job_type, scene_id, status, retry_count,
                    max_retries, error, progress, metadata)
                VALUES (:project_id, :job_type, :scene_id, :status, :retry_count,
                    :max_retries, :error, :progress, :metadata)
                """,
                {
                    "project_id": self.project_id,
                    "job_type": self.job_type,
                    "scene_id": self.scene_id,
                    "status": self.status,
                    "retry_count": self.retry_count,
                    "max_retries": self.max_retries,
                    "error": self.error,
                    "progress": self.progress,
                    "metadata": json.dumps(self.metadata),
                }
            )
            self.id = jid
        else:
            execute(
                """
                UPDATE jobs SET project_id=:project_id, job_type=:job_type, scene_id=:scene_id,
                    status=:status, retry_count=:retry_count, max_retries=:max_retries,
                    error=:error, started_at=:started_at, completed_at=:completed_at,
                    next_retry=:next_retry, progress=:progress, metadata=:metadata
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "project_id": self.project_id,
                    "job_type": self.job_type,
                    "scene_id": self.scene_id,
                    "status": self.status,
                    "retry_count": self.retry_count,
                    "max_retries": self.max_retries,
                    "error": self.error,
                    "started_at": self.started_at,
                    "completed_at": self.completed_at,
                    "next_retry": self.next_retry,
                    "progress": self.progress,
                    "metadata": json.dumps(self.metadata),
                }
            )
        return self.id

    @classmethod
    def get(cls, job_id: int) -> Optional["Job"]:
        row = fetch_one("SELECT * FROM jobs WHERE id = :id", {"id": job_id})
        return cls.from_row(row) if row else None

    @classmethod
    def get_pending(cls, limit: int = 10) -> List["Job"]:
        """Get pending jobs ready for processing."""
        rows = fetch_all_no_commit(
            """
            SELECT * FROM jobs
            WHERE status = 'pending' AND (next_retry IS NULL OR next_retry <= datetime('now'))
            ORDER BY queued_at ASC
            LIMIT :limit
            """,
            {"limit": limit}
        )
        return [cls.from_row(row) for row in rows]

    @classmethod
    def get_failed(cls) -> List["Job"]:
        rows = fetch_all_no_commit(
            "SELECT * FROM jobs WHERE status = 'failed' ORDER BY queued_at DESC"
        )
        return [cls.from_row(row) for row in rows]

    @classmethod
    def list_all(cls, status: Optional[str] = None) -> List["Job"]:
        query = "SELECT * FROM jobs WHERE 1=1"
        params = {}
        if status:
            query += " AND status = :status"
            params["status"] = status
        query += " ORDER BY queued_at DESC"
        rows = fetch_all_no_commit(query, params)
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ Schedule

@dataclass
class Schedule:
    """Scheduled task configuration."""
    id: Optional[int] = None
    module: str = ""
    channel_id: Optional[int] = None
    cron_expression: str = ""
    next_run: Optional[str] = None
    enabled: bool = True
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "module": self.module,
            "channel_id": self.channel_id,
            "cron_expression": self.cron_expression,
            "next_run": self.next_run,
            "enabled": self.enabled,
            "created_at": self.created_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Schedule":
        return cls(
            id=row.get("id"),
            module=row.get("module", ""),
            channel_id=row.get("channel_id"),
            cron_expression=row.get("cron_expression", ""),
            next_run=row.get("next_run"),
            enabled=bool(row.get("enabled", 1)),
            created_at=row.get("created_at"),
        )

    def save(self) -> int:
        if self.id is None:
            sid = insert_and_return_id(
                """
                INSERT INTO schedules (module, channel_id, cron_expression, next_run, enabled)
                VALUES (:module, :channel_id, :cron_expression, :next_run, :enabled)
                """,
                {
                    "module": self.module,
                    "channel_id": self.channel_id,
                    "cron_expression": self.cron_expression,
                    "next_run": self.next_run,
                    "enabled": 1 if self.enabled else 0,
                }
            )
            self.id = sid
        else:
            execute(
                """
                UPDATE schedules SET module=:module, channel_id=:channel_id,
                    cron_expression=:cron_expression, next_run=:next_run, enabled=:enabled
                WHERE id=:id
                """,
                {
                    "id": self.id,
                    "module": self.module,
                    "channel_id": self.channel_id,
                    "cron_expression": self.cron_expression,
                    "next_run": self.next_run,
                    "enabled": 1 if self.enabled else 0,
                }
            )
        return self.id

    @classmethod
    def list_all(cls) -> List["Schedule"]:
        rows = fetch_all_no_commit("SELECT * FROM schedules ORDER BY module")
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ AutomationSetting

@dataclass
class AutomationSetting:
    """Global automation setting."""
    id: Optional[int] = None
    setting_key: str = ""
    setting_value: str = "1"
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "setting_key": self.setting_key,
            "setting_value": self.setting_value,
            "description": self.description,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "AutomationSetting":
        return cls(
            id=row.get("id"),
            setting_key=row.get("setting_key", ""),
            setting_value=row.get("setting_value", "1"),
            description=row.get("description"),
        )

    @classmethod
    def get(cls, setting_key: str) -> Optional["AutomationSetting"]:
        row = fetch_one(
            "SELECT * FROM automation_settings WHERE setting_key = :key",
            {"key": setting_key}
        )
        return cls.from_row(row) if row else None

    @classmethod
    def get_value(cls, setting_key: str, default: str = "1") -> str:
        """Get the value of a setting, or default if not found."""
        setting = cls.get(setting_key)
        return setting.setting_value if setting else default

    @classmethod
    def is_enabled(cls, setting_key: str, default: bool = True) -> bool:
        """Check if a setting is enabled (value = '1')."""
        value = cls.get_value(setting_key, "1" if default else "0")
        return value == "1"

    @classmethod
    def set_value(cls, setting_key: str, setting_value: str) -> None:
        """Set or update a setting value."""
        existing = cls.get(setting_key)
        if existing:
            execute(
                "UPDATE automation_settings SET setting_value = :value WHERE setting_key = :key",
                {"value": setting_value, "key": setting_key}
            )
        else:
            insert_and_return_id(
                "INSERT INTO automation_settings (setting_key, setting_value) VALUES (:key, :value)",
                {"key": setting_key, "value": setting_value}
            )

    @classmethod
    def list_all(cls) -> List["AutomationSetting"]:
        rows = fetch_all_no_commit("SELECT * FROM automation_settings ORDER BY setting_key")
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ Log

@dataclass
class Log:
    """Log entry for error reporting."""
    id: Optional[int] = None
    timestamp: Optional[str] = None
    level: str = "INFO"
    module: Optional[str] = None
    message: str = ""
    error: Optional[str] = None

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Log":
        return cls(
            id=row.get("id"),
            timestamp=row.get("timestamp"),
            level=row.get("level", "INFO"),
            module=row.get("module"),
            message=row.get("message", ""),
            error=row.get("error"),
        )

    @classmethod
    def add(cls, level: str, module: Optional[str], message: str, error: Optional[str] = None) -> int:
        """Add a log entry."""
        return insert_and_return_id(
            """
            INSERT INTO logs (timestamp, level, module, message, error)
            VALUES (datetime('now'), :level, :module, :message, :error)
            """,
            {
                "level": level,
                "module": module,
                "message": message,
                "error": error,
            }
        )

    @classmethod
    def list_recent(cls, limit: int = 100, level: Optional[str] = None) -> List["Log"]:
        query = "SELECT * FROM logs WHERE 1=1"
        params = {}
        if level:
            query += " AND level = :level"
            params["level"] = level
        query += " ORDER BY timestamp DESC LIMIT :limit"
        params["limit"] = limit
        rows = fetch_all_no_commit(query, params)
        return [cls.from_row(row) for row in rows]


# ------------------------------------------------------------------ Dashboard stats

def get_dashboard_stats() -> Dict[str, Any]:
    """Get overview statistics for the dashboard."""
    total_videos = fetch_one(
        "SELECT COUNT(*) as count FROM final_videos WHERE status = 'completed'"
    )
    published_videos = fetch_one(
        "SELECT COUNT(*) as count FROM final_videos WHERE youtube_upload_status = 'completed'"
    )
    pending_videos = fetch_one(
        "SELECT COUNT(*) as count FROM final_videos WHERE status IN ('pending', 'rendering')"
    )
    failed_jobs = fetch_one(
        "SELECT COUNT(*) as count FROM jobs WHERE status = 'failed'"
    )
    active_projects = fetch_one(
        "SELECT COUNT(*) as count FROM projects WHERE status = 'active'"
    )
    pending_jobs = fetch_one(
        "SELECT COUNT(*) as count FROM jobs WHERE status = 'pending'"
    )
    waiting_jobs = fetch_one(
        "SELECT COUNT(*) as count FROM jobs WHERE status = 'waiting_for_reset'"
    )
    total_scenes = fetch_one(
        "SELECT COUNT(*) as count FROM scenes"
    )
    completed_scenes = fetch_one(
        "SELECT COUNT(*) as count FROM scenes WHERE status = 'completed'"
    )

    return {
        "total_videos": total_videos["count"] if total_videos else 0,
        "published_videos": published_videos["count"] if published_videos else 0,
        "pending_videos": pending_videos["count"] if pending_videos else 0,
        "failed_jobs": failed_jobs["count"] if failed_jobs else 0,
        "active_projects": active_projects["count"] if active_projects else 0,
        "pending_jobs": pending_jobs["count"] if pending_jobs else 0,
        "waiting_jobs": waiting_jobs["count"] if waiting_jobs else 0,
        "total_scenes": total_scenes["count"] if total_scenes else 0,
        "completed_scenes": completed_scenes["count"] if completed_scenes else 0,
    }
