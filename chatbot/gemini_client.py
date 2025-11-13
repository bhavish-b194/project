import os
import logging
import time
from typing import List, Dict, Optional

logger = logging.getLogger(__name__)

# Lazy import to avoid hard dependency if package is missing
_genai = None

# Try to load .env automatically (best effort)
try:
    from dotenv import load_dotenv  # type: ignore
    # Load from project root and current dir
    load_dotenv(dotenv_path=os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'))
    load_dotenv()
except Exception:
    pass


def _ensure_loaded() -> bool:
    global _genai
    if _genai is not None:
        return True
    try:
        import google.generativeai as genai  # type: ignore
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not api_key:
            logger.warning("Gemini API key not found in environment (GEMINI_API_KEY/GOOGLE_API_KEY)")
            return False
        genai.configure(api_key=api_key)
        _genai = genai
        return True
    except Exception as e:
        logger.warning(f"Gemini client not available: {e}")
        return False


def _build_context_snippet(schemes: List[Dict], language: str) -> str:
    items = []
    for s in schemes[:5]:
        title = s.get('title') or ''
        desc = s.get('short_description') or s.get('description') or ''
        benefits = s.get('benefits') or ''
        eligibility = s.get('eligibility_criteria') or ''
        link = s.get('application_link') or s.get('source_url') or ''
        sector = s.get('sector') or ''
        part = f"Title: {title}\nSector: {sector}\nDescription: {desc}\nBenefits: {benefits}\nEligibility: {eligibility}\nLink: {link}"
        items.append(part)
    header = "Context: Government scheme search results from database (PostgreSQL/MongoDB). Use these as the factual source."
    return header + "\n\n" + "\n\n---\n\n".join(items)


def gemini_enhance_response(query: str, language: str, base_text: str, schemes: List[Dict], intent: str) -> Optional[str]:
    """Use Gemini to rewrite the response in a friendly, detailed style, grounded in provided schemes.
    Returns enhanced text or None on failure.
    """
    if not _ensure_loaded():
        return None
    try:
        model_name = os.environ.get("GEMINI_MODEL", "gemini-1.5-flash")
        model = _genai.GenerativeModel(model_name)
        context = _build_context_snippet(schemes, language)
        system_style = (
            "You are a helpful, friendly assistant for Indian government schemes. "
            "Start with 2-3 friendly sentences, then provide detailed bullet points (benefits, eligibility, process). "
            "Use the provided context as the primary source. If a field is clipped or missing, carefully complete the sentence and fill small gaps using your general knowledge, but: "
            "- clearly mark uncertain or inferred details (e.g., 'Typically', 'In most cases'). "
            "- avoid fabricating exact monetary figures or dates unless highly confident. "
            "- prefer citing or pointing to the official link for authoritative details. "
            "Prefer the conversation language ('en' or 'kn'). Keep the tone warm and clear."
        )
        prompt = (
            f"{system_style}\n\n"
            f"User query: {query}\n"
            f"Detected intent: {intent}\n"
            f"Language: {language}\n\n"
            f"Base answer (from database):\n{base_text}\n\n"
            f"{context}\n\n"
            "Rewrite and enrich the base answer. Use the context as ground truth; where the context is incomplete, carefully complete the thought and label any inferred details. "
            "Include: a friendly intro, top 3-5 key points (benefits/eligibility/process), and a clear call-to-action with the official link if present."
        )
        attempts = 1
        try:
            attempts = int(os.environ.get("GEMINI_RETRIES", "2"))
        except Exception:
            attempts = 2
        backoff = 0.6
        last_exc = None
        resp = None
        for i in range(max(1, attempts)):
            try:
                resp = model.generate_content(prompt)
                break
            except Exception as e:
                last_exc = e
                if i < attempts - 1:
                    time.sleep(backoff)
                    backoff *= 1.6
                else:
                    raise
        text = getattr(resp, 'text', None)
        if not text:
            # SDK variants may use .candidates[0].content.parts[0].text
            try:
                candidates = getattr(resp, 'candidates', [])
                if candidates and candidates[0].content.parts:
                    text = candidates[0].content.parts[0].text
            except Exception:
                text = None
        return text
    except Exception as e:
        logger.warning(f"Gemini enhancement failed: {e}")
        return None


def gemini_is_greeting(message: str) -> Optional[bool]:
    """Classify whether the user message is a greeting using Gemini.
    Returns True for greeting, False for other, or None if unavailable/failure.
    """
    if not _ensure_loaded():
        return None
    try:
        model_name = os.environ.get("GEMINI_MODEL", "gemini-1.5-flash")
        model = _genai.GenerativeModel(model_name)
        prompt = (
            "You are a strict classifier. Decide if the user message is a greeting.\n"
            "GREETINGS include: hello, hi, hey, how are you, good morning/afternoon/evening, namaste, namaskara, etc.\n"
            "If it is a greeting, reply with exactly: GREETING\n"
            "Otherwise reply with exactly: OTHER\n"
            f"Message: {message}"
        )
        resp = model.generate_content(prompt)
        text = getattr(resp, 'text', '') or ''
        text = (text or '').strip().upper()
        if 'GREETING' in text and 'OTHER' not in text:
            return True
        if 'OTHER' in text and 'GREETING' not in text:
            return False
        # Defensive fallback on candidates
        try:
            candidates = getattr(resp, 'candidates', [])
            if candidates and candidates[0].content.parts:
                alt = candidates[0].content.parts[0].text.strip().upper()
                if alt == 'GREETING':
                    return True
                if alt == 'OTHER':
                    return False
        except Exception:
            pass
        return None
    except Exception as e:
        logger.warning(f"Gemini greeting classification failed: {e}")
        return None


def gemini_classify_intent(message: str) -> Optional[Dict[str, str]]:
    """Classify user intent using Gemini. Returns dict with keys:
    intent in {greeting, sector_query, scheme_query, application_date_query, application_general, unknown},
    sector (optional), scheme_name (optional).
    Returns None on failure/unavailable.
    """
    if not _ensure_loaded():
        return None
    try:
        model_name = os.environ.get("GEMINI_MODEL", "gemini-1.5-flash")
        model = _genai.GenerativeModel(model_name)
        prompt = (
            "You are an intent classifier for Indian government scheme queries.\n"
            "Return a single JSON object with keys: intent, sector, scheme_name.\n"
            "intent must be one of: greeting, sector_query, scheme_query, application_date_query, application_general, unknown.\n"
            "If sector or scheme_name is not applicable, set it to an empty string.\n"
            "Examples of sectors: agriculture, health, education, employment.\n"
            "Application date queries include questions about last date, deadline, closing date.\n"
            "Application_general includes: where/how to apply, where to register, how to check status, required documents, without specifying a specific date.\n"
            f"Message: {message}\n"
            "Respond with JSON only."
        )
        resp = model.generate_content(prompt)
        text = getattr(resp, 'text', '') or ''
        raw = (text or '').strip()
        import json as _json
        try:
            data = _json.loads(raw)
        except Exception:
            # Try extracting first JSON object if wrapped
            import re as _re
            m = _re.search(r"\{[\s\S]*\}", raw)
            if not m:
                return None
            try:
                data = _json.loads(m.group(0))
            except Exception:
                return None
        intent = (data.get('intent') or '').strip()
        sector = (data.get('sector') or '').strip()
        scheme_name = (data.get('scheme_name') or '').strip()
        if intent not in {"greeting", "sector_query", "scheme_query", "application_date_query", "application_general", "unknown"}:
            return None
        return {"intent": intent, "sector": sector, "scheme_name": scheme_name}
    except Exception as e:
        logger.warning(f"Gemini intent classification failed: {e}")
        return None


def gemini_answer(question: str) -> Optional[str]:
    """Generate an answer from Gemini for the given question. Returns text or None on failure."""
    if not _ensure_loaded():
        return None
    try:
        model_name = os.environ.get("GEMINI_MODEL", "gemini-1.5-flash")
        model = _genai.GenerativeModel(model_name)
        attempts = 1
        try:
            attempts = int(os.environ.get("GEMINI_RETRIES", "2"))
        except Exception:
            attempts = 2
        backoff = 0.6
        resp = None
        for i in range(max(1, attempts)):
            try:
                resp = model.generate_content(question)
                break
            except Exception as e:
                if i < attempts - 1:
                    time.sleep(backoff)
                    backoff *= 1.6
                else:
                    raise
        text = getattr(resp, 'text', '') or ''
        text = text.strip()
        return text or None
    except Exception as e:
        logger.warning(f"Gemini answer failed: {e}")
        return None
