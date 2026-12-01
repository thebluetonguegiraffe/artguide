import base64
import logging
import string
import time
from numpy import random
from pydantic import BaseModel
from typing import Any, Dict, List, Optional, Union
from concurrent.futures import ThreadPoolExecutor

from src.agent.prompts import Prompts
from src.agent.model_factory import ModelSpec
from langchain_core.messages import HumanMessage, SystemMessage

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s"
)
logger = logging.getLogger(__name__)


def _describe_api_error(exc: Exception) -> str:
    """Flatten a provider exception into one loggable line, body included."""
    parts = [f"{type(exc).__name__}: {exc}"]
    status = getattr(exc, "status_code", None)
    if status is not None:
        parts.append(f"status={status}")
    body = getattr(exc, "body", None)
    if body:
        parts.append(f"body={body}")
    return " | ".join(parts)


def _is_transient(exc: Exception) -> bool:
    """Is this worth retrying? Capacity, rate limits and empty generations are."""
    status = getattr(exc, "status_code", None)
    if status in (429, 500, 502, 503):
        return True
    body = getattr(exc, "body", None) or {}
    return isinstance(body, dict) and body.get("code") == "json_validate_failed"


class ChatArtworkInfo(BaseModel):
    # Every field defaults to None: the vision model is asked for free-form JSON and
    # legitimately omits keys it cannot determine, which would otherwise fail parsing.
    title: Optional[str] = None
    artist: Optional[str] = None
    year: Optional[Union[str, int]] = None  # models return the year as a bare number
    museum: Optional[str] = None
    description: Optional[str] = None

    def to_dict(self):
        return {
            "title": self.title,
            "artist": self.artist,
            "year": str(self.year) if self.year is not None else None,
            "museum": self.museum,
            "description": self.description.replace("*", "") if self.description else None,
        }


class LLMTools:

    LANGUAGE_MAPPER = {"ca": "català", "es": "español", "en": "english"}

    MODEL_ATTEMPTS = 2
    MODEL_RETRY_WAIT = 2  # seconds, multiplied by the attempt number

    def __init__(
        self,
        vision: ModelSpec,
        description: ModelSpec,
        judge_ensemble: bool = False,
        first_vision: Optional[ModelSpec] = None,
        second_vision: Optional[ModelSpec] = None,
        judge: Optional[ModelSpec] = None,
    ):
        self.vision = vision
        self.description = description
        self.judge_ensemble = judge_ensemble
        # Ensemble members default to the single vision model when left unset.
        self.first_vision = first_vision or vision
        self.second_vision = second_vision or vision
        self.judge = judge or vision

        self.prompts = Prompts

    # ---------- public API ----------

    def identify_artwork(
        self, image_path: str, language: str, n_words: int, candidates: List[Dict] = None
    ) -> Dict:
        """Deep-search identification. Single vision call by default; falls back
        to the two-blind-opinions + judge ensemble when `judge_ensemble` is
        enabled in config."""

        image_content = self._load_image_content(image_path)
        clip_evidence_block = self._format_clip_evidence(candidates)

        if self.judge_ensemble:
            result = self._identify_with_judge(
                image_content=image_content,
                clip_evidence_block=clip_evidence_block,
                language=language,
                n_words=n_words,
            )
        else:
            result = self._identify_single(
                image_content=image_content,
                clip_evidence_block=clip_evidence_block,
                language=language,
                n_words=n_words,
            )

        logger.info(f"Identified: title={result['title']!r} artist={result['artist']!r}")
        return result

    def enrich_painting(self, title: str, language: str, n_words: int) -> Dict:
        """Text-only description for a painting already identified via CLIP."""

        logger.info(f"Generating description: {title}")
        inference = self.description.structured(ChatArtworkInfo)

        prompt = self.prompts.DESCRIPTION_GENERATION.format(
            language=language, n_words=n_words, title=title
        )
        response = inference.invoke(
            [SystemMessage(content=self.prompts.SYSTEM_GUIDELINES), HumanMessage(content=prompt)]
        )
        return response.to_dict()

    # ---------- deep-search paths ----------

    def _identify_single(
        self,
        image_content: Dict,
        clip_evidence_block: str,
        language: str,
        n_words: int,
    ) -> Dict:
        inference = self.vision.structured(ChatArtworkInfo)
        prompt = self.prompts.ART_IDENTIFICATION_PROMPT.format(
            language=self.LANGUAGE_MAPPER[language],
            n_words=n_words,
            clip_evidence_block=clip_evidence_block,
        )
        messages = [
            SystemMessage(content=self.prompts.SYSTEM_GUIDELINES),
            HumanMessage(content=[{"type": "text", "text": prompt}, image_content]),
        ]
        return self._invoke_with_retry(inference, messages, label="vision_model")

    def _identify_with_judge(
        self,
        image_content: Dict,
        clip_evidence_block: str,
        language: str,
        n_words: int,
    ) -> Dict:
        """Two independent blind opinions arbitrated by a judge. Neither blind
        model sees the other's answer or CLIP's hint -- the judge integrates
        everything over anonymized options."""

        first_inference = self.first_vision.structured(ChatArtworkInfo)
        second_inference = self.second_vision.structured(ChatArtworkInfo)
        judge_inference = self.judge.structured(ChatArtworkInfo)

        blind_prompt = self.prompts.ART_IDENTIFICATION_PROMPT.format(
            language=self.LANGUAGE_MAPPER[language],
            n_words=n_words,
            clip_evidence_block="",
        )
        blind_messages = [
            SystemMessage(content=self.prompts.SYSTEM_GUIDELINES),
            HumanMessage(content=[{"type": "text", "text": blind_prompt}, image_content]),
        ]

        # Independent network requests -- run concurrently so wall-clock cost
        # is bounded by the slower one, not the sum.
        with ThreadPoolExecutor(max_workers=2) as executor:
            first_future = executor.submit(
                self._invoke_with_retry, first_inference, blind_messages, "first_vision_model"
            )
            second_future = executor.submit(
                self._invoke_with_retry, second_inference, blind_messages, "second_vision_model"
            )
            first_result = first_future.result()
            second_result = second_future.result()

        logger.info(
            f"Blind opinions -- "
            f"first: title={first_result['title']!r} artist={first_result['artist']!r} | "
            f"second: title={second_result['title']!r} artist={second_result['artist']!r}"
        )

        options = [first_result, second_result]
        random.shuffle(options)
        options_block = "\n".join(
            f"Option {letter}: title={opt['title']!r}, artist={opt.get('artist', '')!r}"
            for letter, opt in zip(string.ascii_uppercase, options)
        )

        judge_prompt = self.prompts.ART_IDENTIFICATION_JUDGE_PROMPT.format(
            language=self.LANGUAGE_MAPPER[language],
            n_words=n_words,
            options_block=options_block,
            clip_evidence_block=clip_evidence_block,
        )
        judge_messages = [
            SystemMessage(content=self.prompts.SYSTEM_GUIDELINES),
            HumanMessage(content=[{"type": "text", "text": judge_prompt}, image_content]),
        ]
        return self._invoke_with_retry(judge_inference, judge_messages, label="judge_model")

    # ---------- helpers ----------

    def _load_image_content(self, image_path: str) -> Dict:
        with open(image_path, "rb") as img:
            image_b64 = base64.b64encode(img.read()).decode("utf-8")
        logger.info(f"Deep analysis on image: {image_path} ({len(image_b64) / 1e6:.2f}MB base64)")
        return {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + image_b64},
        }

    def _format_clip_evidence(self, candidates: Optional[List[Dict]]) -> str:
        if not candidates:
            return ""
        lines = []
        for candidate in candidates:
            if not candidate.get("title"):
                continue
            artist_clause = (
                f", artist: {candidate['artist']!r}" if candidate.get("artist") else ""
            )
            score = candidate.get("score")
            score_clause = (
                f", visual similarity score: {score:.3f}" if score is not None else ""
            )
            lines.append(f"  - title: {candidate['title']!r}{artist_clause}{score_clause}")
        if not lines:
            return ""
        logger.info(f"Including {len(lines)} CLIP evidence candidate(s): {lines}")
        return (
            "Evidence candidates -- visual similarity search against the indexed "
            "artwork database (vector-similarity matches, not opinions):\n"
            + "\n".join(lines)
            + "\n\n"
        )

    def _invoke_with_retry(self, inference: Any, messages: List, label: str) -> Dict:
        for attempt in range(1, self.MODEL_ATTEMPTS + 1):
            try:
                response = inference.invoke(messages)
                return response.to_dict()
            except Exception as exc:
                logger.error(
                    f"{label} failed (attempt {attempt}/{self.MODEL_ATTEMPTS}): "
                    f"{_describe_api_error(exc)}"
                )
                if attempt == self.MODEL_ATTEMPTS or not _is_transient(exc):
                    raise
                time.sleep(self.MODEL_RETRY_WAIT * attempt)
