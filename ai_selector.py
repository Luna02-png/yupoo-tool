#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Local OpenCLIP scorer for Yupoo product images.

- Runs locally.
- No OpenAI API.
- Uses CPU when CUDA is unavailable.
- Loads the model only when first needed.
- Returns None when AI is unavailable, allowing the old selector to continue.
"""

import io
import hashlib
import threading
from functools import lru_cache
from typing import Optional, Dict, Any

import torch
import open_clip
from PIL import Image, UnidentifiedImageError


# =========================================================
# CONFIG
# =========================================================

MODEL_NAME = "ViT-B-32"
PRETRAINED_NAME = "laion2b_s34b_b79k"

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

# AI confidence required before applying a strong bonus.
AI_GOOD_THRESHOLD = 0.58

# AI confidence below this value receives a penalty.
AI_BAD_THRESHOLD = 0.38


# =========================================================
# PROMPTS
# =========================================================

# Positive prompts describe images suitable for supplier/product checking.
POSITIVE_PROMPTS = [
    "a clear ecommerce product photo showing the complete product",
    "a full product visible in the image",
    "a clean supplier product image",
    "a centered fashion product photo",
    "a complete sneaker product photo",
    "a complete clothing product photo",
    "a full view of a shoe",
    "a full view of a garment",
    "a person clearly wearing the complete fashion product",
]

# Negative prompts describe unsuitable hero images.
NEGATIVE_PROMPTS = [
    "a close up detail of fabric",
    "a close up detail of a logo",
    "a close up detail of stitching",
    "a close up detail of a zipper",
    "a product tag or clothing label",
    "a size chart",
    "a measurement chart",
    "product packaging only",
    "a cropped partial product",
    "an empty background",
    "a website logo",
    "a blurry low quality image",
]


# =========================================================
# LAZY MODEL STATE
# =========================================================

_MODEL = None
_PREPROCESS = None
_TOKENIZER = None
_POSITIVE_FEATURES = None
_NEGATIVE_FEATURES = None

_MODEL_LOCK = threading.Lock()
_MODEL_FAILED = False


def _normalize_features(features: torch.Tensor) -> torch.Tensor:
    """Normalize CLIP feature vectors."""
    return features / features.norm(dim=-1, keepdim=True).clamp(min=1e-12)


def _load_model() -> bool:
    """
    Load OpenCLIP only when the first image needs scoring.

    Returns:
        True when the model is ready.
        False when loading failed.
    """
    global _MODEL
    global _PREPROCESS
    global _TOKENIZER
    global _POSITIVE_FEATURES
    global _NEGATIVE_FEATURES
    global _MODEL_FAILED

    if _MODEL is not None:
        return True

    if _MODEL_FAILED:
        return False

    with _MODEL_LOCK:
        if _MODEL is not None:
            return True

        if _MODEL_FAILED:
            return False

        try:
            print(
                f"[AI SELECTOR] Loading OpenCLIP "
                f"{MODEL_NAME}/{PRETRAINED_NAME} on {DEVICE}"
            )

            model, _, preprocess = open_clip.create_model_and_transforms(
                MODEL_NAME,
                pretrained=PRETRAINED_NAME,
            )

            tokenizer = open_clip.get_tokenizer(MODEL_NAME)

            model = model.to(DEVICE)
            model.eval()

            positive_tokens = tokenizer(POSITIVE_PROMPTS).to(DEVICE)
            negative_tokens = tokenizer(NEGATIVE_PROMPTS).to(DEVICE)

            with torch.inference_mode():
                positive_features = model.encode_text(positive_tokens)
                negative_features = model.encode_text(negative_tokens)

                positive_features = _normalize_features(positive_features)
                negative_features = _normalize_features(negative_features)

            _MODEL = model
            _PREPROCESS = preprocess
            _TOKENIZER = tokenizer
            _POSITIVE_FEATURES = positive_features
            _NEGATIVE_FEATURES = negative_features

            print("[AI SELECTOR] OpenCLIP ready")
            return True

        except Exception as e:
            _MODEL_FAILED = True
            print(f"[AI SELECTOR DISABLED] Could not load OpenCLIP: {e}")
            return False


def _prepare_image(content: bytes) -> Image.Image:
    """Open image bytes safely and return an RGB image."""
    image = Image.open(io.BytesIO(content))
    image.load()
    return image.convert("RGB")


def _content_hash(content: bytes) -> str:
    """Create a stable cache key for image bytes."""
    return hashlib.sha1(content).hexdigest()


@lru_cache(maxsize=512)
def _score_cached(image_hash: str, content: bytes) -> Optional[Dict[str, Any]]:
    """
    Internal cached OpenCLIP scoring.

    image_hash is included so equivalent images can be identified clearly.
    """
    del image_hash

    if not _load_model():
        return None

    try:
        image = _prepare_image(content)
        image_tensor = _PREPROCESS(image).unsqueeze(0).to(DEVICE)

        with torch.inference_mode():
            image_features = _MODEL.encode_image(image_tensor)
            image_features = _normalize_features(image_features)

            positive_similarities = (
                image_features @ _POSITIVE_FEATURES.T
            ).squeeze(0)

            negative_similarities = (
                image_features @ _NEGATIVE_FEATURES.T
            ).squeeze(0)

            best_positive_value, best_positive_index = (
                positive_similarities.max(dim=0)
            )
            best_negative_value, best_negative_index = (
                negative_similarities.max(dim=0)
            )

            positive_mean = positive_similarities.mean()
            negative_mean = negative_similarities.mean()

            # Compare positive and negative meaning through a two-class softmax.
            comparison_logits = torch.stack([
                positive_mean,
                negative_mean,
            ]) * 100.0

            confidence = torch.softmax(
                comparison_logits,
                dim=0,
            )[0].item()

        best_positive_prompt = POSITIVE_PROMPTS[
            int(best_positive_index.item())
        ]
        best_negative_prompt = NEGATIVE_PROMPTS[
            int(best_negative_index.item())
        ]

        return {
            "confidence": float(confidence),
            "positive_similarity": float(positive_mean.item()),
            "negative_similarity": float(negative_mean.item()),
            "best_positive_similarity": float(
                best_positive_value.item()
            ),
            "best_negative_similarity": float(
                best_negative_value.item()
            ),
            "best_positive_prompt": best_positive_prompt,
            "best_negative_prompt": best_negative_prompt,
            "device": DEVICE,
        }

    except (UnidentifiedImageError, OSError) as e:
        print(f"[AI SELECTOR IMAGE ERROR] {e}")
        return None

    except Exception as e:
        print(f"[AI SELECTOR SCORE ERROR] {e}")
        return None


def score_product_image_bytes(
    content: bytes,
) -> Optional[Dict[str, Any]]:
    """
    Score one product image.

    Returns a dictionary such as:

        {
            "confidence": 0.72,
            "positive_similarity": 0.25,
            "negative_similarity": 0.20,
            ...
        }

    Returns None if AI is unavailable or the image cannot be processed.
    """
    if not content:
        return None

    try:
        image_hash = _content_hash(content)
        return _score_cached(image_hash, content)
    except Exception as e:
        print(f"[AI SELECTOR ERROR] {e}")
        return None


# =========================================================
# FULL PRODUCT vs CLOSE-UP (zero-shot, per-prompt softmax)
# =========================================================

FULL_PRODUCT_PROMPTS = [
    "a product photo of a complete pair of shorts",
    "a product photo of complete pants",
    "a product photo of a complete t-shirt",
    "a product photo of a complete hoodie or jacket",
    "a product photo of a complete garment laid flat",
    "a complete garment on a hanger",
    "a product photo of a complete shoe",
    "a product photo of a complete bag",
    "a product photo of a complete hat",
    "several complete clothing items in different colors side by side",
    "a person wearing a complete outfit",
]

CLOSE_UP_PROMPTS = [
    "a close-up photo of a logo",
    "a close-up of an embroidered patch",
    "a close-up of a printed graphic on fabric",
    "a close-up of fabric texture",
    "a close-up of stitching or a seam",
    "a close-up of a drawstring or waistband",
    "a close-up of a pocket",
    "a close-up of a zipper",
    "a clothing tag or label",
    "a hang tag",
    "a size chart table",
    "a shoe box or packaging",
]

_FVD_FEATURES = None
_FVD_LOCK = threading.Lock()


def _full_vs_detail_features():
    global _FVD_FEATURES
    if _FVD_FEATURES is not None:
        return _FVD_FEATURES
    if not _load_model():
        return None
    with _FVD_LOCK:
        if _FVD_FEATURES is None:
            tokens = _TOKENIZER(FULL_PRODUCT_PROMPTS + CLOSE_UP_PROMPTS).to(DEVICE)
            with torch.inference_mode():
                _FVD_FEATURES = _normalize_features(_MODEL.encode_text(tokens))
    return _FVD_FEATURES


@lru_cache(maxsize=1024)
def _full_vs_detail_cached(image_hash: str, content: bytes) -> Optional[Dict[str, Any]]:
    del image_hash
    text_features = _full_vs_detail_features()
    if text_features is None:
        return None
    try:
        image = _prepare_image(content)
        image_tensor = _PREPROCESS(image).unsqueeze(0).to(DEVICE)
        with torch.inference_mode():
            image_features = _normalize_features(_MODEL.encode_image(image_tensor))
            probs = torch.softmax((image_features @ text_features.T).squeeze(0) * 100.0, dim=0)
        n_full = len(FULL_PRODUCT_PROMPTS)
        p_full = float(probs[:n_full].sum().item())
        top = int(probs.argmax().item())
        return {
            "p_full": p_full,
            "top_prompt": (FULL_PRODUCT_PROMPTS + CLOSE_UP_PROMPTS)[top],
            "top_prob": float(probs[top].item()),
            "device": DEVICE,
        }
    except Exception as e:
        print(f"[AI FULL-vs-DETAIL ERROR] {e}")
        return None


def classify_full_vs_detail(content: bytes) -> Optional[Dict[str, Any]]:
    """
    Zero-shot check: is this a complete product photo or a close-up/tag/chart?

    Returns {"p_full": 0..1, "top_prompt": str, ...}, or None if AI is unavailable.
    """
    if not content:
        return None
    try:
        return _full_vs_detail_cached(_content_hash(content), content)
    except Exception as e:
        print(f"[AI FULL-vs-DETAIL ERROR] {e}")
        return None


# =========================================================
# SHOE VIEW: side profile (identifies the model) vs sole/heel/top/close-up
# =========================================================

SHOE_SIDE_PROMPTS = [
    "a side profile photo of a sneaker",
    "a side view of a shoe on a white background",
    "a pair of sneakers seen from the side",
    "a three-quarter side view of a sneaker",
]

SHOE_OTHER_PROMPTS = [
    "the sole of a shoe seen from below",
    "the bottom outsole of a pair of sneakers",
    "the back heels of a pair of shoes",
    "two shoes seen from behind showing the heel tabs",
    "a top-down view of shoes from above",
    "the front toe of a pair of shoes",
    "a close-up detail of a shoe",
    "a shoe box",
    "a size chart",
    "a person wearing shoes",
    "a hand holding shoes",
]

_SHOE_FEATURES = None
_SHOE_LOCK = threading.Lock()


def _shoe_view_features():
    global _SHOE_FEATURES
    if _SHOE_FEATURES is not None:
        return _SHOE_FEATURES
    if not _load_model():
        return None
    with _SHOE_LOCK:
        if _SHOE_FEATURES is None:
            tokens = _TOKENIZER(SHOE_SIDE_PROMPTS + SHOE_OTHER_PROMPTS).to(DEVICE)
            with torch.inference_mode():
                _SHOE_FEATURES = _normalize_features(_MODEL.encode_text(tokens))
    return _SHOE_FEATURES


@lru_cache(maxsize=1024)
def _shoe_view_cached(image_hash: str, content: bytes) -> Optional[Dict[str, Any]]:
    del image_hash
    text_features = _shoe_view_features()
    if text_features is None:
        return None
    try:
        image = _prepare_image(content)
        image_tensor = _PREPROCESS(image).unsqueeze(0).to(DEVICE)
        with torch.inference_mode():
            image_features = _normalize_features(_MODEL.encode_image(image_tensor))
            probs = torch.softmax((image_features @ text_features.T).squeeze(0) * 100.0, dim=0)
        prompts = SHOE_SIDE_PROMPTS + SHOE_OTHER_PROMPTS
        top = int(probs.argmax().item())
        return {
            "p_side": float(probs[:len(SHOE_SIDE_PROMPTS)].sum().item()),
            "top_prompt": prompts[top],
            "top_prob": float(probs[top].item()),
            "device": DEVICE,
        }
    except Exception as e:
        print(f"[AI SHOE VIEW ERROR] {e}")
        return None


def classify_shoe_view(content: bytes) -> Optional[Dict[str, Any]]:
    """
    Zero-shot: does this photo show the shoe from the side (so the model is recognisable)?

    Returns {"p_side": 0..1, "top_prompt": str, ...}, or None if AI is unavailable.
    """
    if not content:
        return None
    try:
        return _shoe_view_cached(_content_hash(content), content)
    except Exception as e:
        print(f"[AI SHOE VIEW ERROR] {e}")
        return None


# =========================================================
# GARMENT COLOUR NAME (model / lifestyle photos)
# =========================================================
# Pixel colour of a model photo is dominated by the room and the jeans; naming the
# garment colour with CLIP is robust to pose, background and lighting.

GARMENT_COLORS = [
    "white", "black", "grey", "navy blue", "blue", "light blue", "red", "pink",
    "green", "olive green", "yellow", "beige", "brown", "orange", "purple",
]

_COLOR_FEATURES = None
_COLOR_LOCK = threading.Lock()


def _garment_color_features():
    global _COLOR_FEATURES
    if _COLOR_FEATURES is not None:
        return _COLOR_FEATURES
    if not _load_model():
        return None
    with _COLOR_LOCK:
        if _COLOR_FEATURES is None:
            tokens = _TOKENIZER([f"a {c} garment" for c in GARMENT_COLORS]).to(DEVICE)
            with torch.inference_mode():
                _COLOR_FEATURES = _normalize_features(_MODEL.encode_text(tokens))
    return _COLOR_FEATURES


@lru_cache(maxsize=1024)
def _garment_color_cached(image_hash: str, content: bytes) -> Optional[Dict[str, Any]]:
    del image_hash
    text_features = _garment_color_features()
    if text_features is None:
        return None
    try:
        image = _prepare_image(content)
        image_tensor = _PREPROCESS(image).unsqueeze(0).to(DEVICE)
        with torch.inference_mode():
            image_features = _normalize_features(_MODEL.encode_image(image_tensor))
            probs = torch.softmax((image_features @ text_features.T).squeeze(0) * 100.0, dim=0)
        top = int(probs.argmax().item())
        return {"color": GARMENT_COLORS[top], "prob": float(probs[top].item()), "device": DEVICE}
    except Exception as e:
        print(f"[AI GARMENT COLOR ERROR] {e}")
        return None


def classify_garment_color(content: bytes) -> Optional[Dict[str, Any]]:
    """Zero-shot colour name of the main garment: {"color": "navy blue", "prob": 0.98} or None."""
    if not content:
        return None
    try:
        return _garment_color_cached(_content_hash(content), content)
    except Exception as e:
        print(f"[AI GARMENT COLOR ERROR] {e}")
        return None


def calculate_ai_score_adjustment(
    confidence: Optional[float],
) -> float:
    """
    Convert AI confidence into a bonus or penalty for the old selector.

    The old rule-based score remains active.

    Returns:
        Positive number: AI believes this is a good complete product image.
        Negative number: AI believes this is probably a detail/bad image.
        0: AI unavailable or uncertain.
    """
    if confidence is None:
        return 0.0

    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        return 0.0

    if confidence >= 0.82:
        return 420.0

    if confidence >= 0.72:
        return 300.0

    if confidence >= AI_GOOD_THRESHOLD:
        return 170.0

    if confidence <= 0.20:
        return -520.0

    if confidence <= 0.30:
        return -340.0

    if confidence <= AI_BAD_THRESHOLD:
        return -180.0

    return 0.0