"""
Voice processing module for speech-to-text and text-to-speech functionality
Supports multiple Indian languages including Kannada, Hindi, and English
"""

import os
import tempfile
import whisper
import pyttsx3
from gtts import gTTS
import io
import base64
from django.conf import settings
import logging
import torchaudio
import torch
import shutil

logger = logging.getLogger(__name__)


class VoiceProcessor:
    """Handles voice processing operations"""
    
    def __init__(self):
        self.whisper_model = None
        self.tts_engine = None
        self._load_models()
    
    def _load_models(self):
        """Load Whisper model for speech recognition"""
        try:
            # Check if we're on Windows and adjust model loading
            import platform
            if platform.system() == "Windows":
                # Prefer 'base' for better accuracy; fallback to 'tiny' if needed
                try:
                    self.whisper_model = whisper.load_model("base")
                except Exception:
                    self.whisper_model = whisper.load_model("tiny")
            else:
                self.whisper_model = whisper.load_model("base")
            logger.info("Whisper model loaded successfully")
        except Exception as e:
            logger.error(f"Failed to load Whisper model: {e}")
            # Try to load tiny model as fallback
            try:
                self.whisper_model = whisper.load_model("tiny")
                logger.info("Whisper tiny model loaded as fallback")
            except Exception as e2:
                logger.error(f"Failed to load even tiny model: {e2}")
                self.whisper_model = None
    
    def _get_tts_engine(self):
        """Initialize text-to-speech engine"""
        if self.tts_engine is None:
            try:
                # On Windows, prefer SAPI5 driver explicitly for stability
                import platform
                if platform.system() == "Windows":
                    try:
                        self.tts_engine = pyttsx3.init(driverName='sapi5')
                    except Exception:
                        self.tts_engine = pyttsx3.init()
                else:
                    self.tts_engine = pyttsx3.init()
                # Configure voice properties
                voices = self.tts_engine.getProperty('voices')
                if voices:
                    # Try to find a suitable voice for Indian languages
                    for voice in voices:
                        if 'hindi' in voice.name.lower() or 'indian' in voice.name.lower():
                            self.tts_engine.setProperty('voice', voice.id)
                            break
                
                # Set speech rate and volume
                self.tts_engine.setProperty('rate', 150)  # Speed of speech
                self.tts_engine.setProperty('volume', 0.9)  # Volume level
                logger.info("TTS engine initialized successfully")
            except Exception as e:
                logger.error(f"Failed to initialize TTS engine: {e}")
                self.tts_engine = None
        return self.tts_engine
    
    def _domain_initial_prompt(self, language: str) -> str:
        """Provide a domain-specific prompt to bias Whisper towards government scheme vocabulary."""
        lang = (language or 'en').lower()
        base_en = (
            "Government schemes, SSP scholarship, Karnataka SSP, scholarship, benefits, eligibility, application, "
            "yojana, scheme, department, ministry, students, education, employment, health."
        )
        base_kn = (
            "ಸರ್ಕಾರಿ ಯೋಜನೆಗಳು, ಎಸ್‌ಎಸ್‌ಪಿ ವಿದ್ಯಾರ್ಥಿವೇತನ, ಕರ್ನಾಟಕ SSP, ವಿದ್ಯಾರ್ಥಿವೇತನ, ಲಾಭಗಳು, ಅರ್ಹತೆ, ಅರ್ಜಿ, ಯೋಜನೆ."
        )
        return base_kn if lang.startswith('kn') else base_en

    def _apply_domain_corrections(self, language: str, text: str) -> str:
        """Fix common domain-specific misrecognitions in the transcript.
        Keep simple, conservative replacements.
        """
        try:
            if not text:
                return text
            import re
            replacements = [
                (r"ess[- ]?based partnership", "SSP scholarship"),
                (r"ssp scholar(?:ship| ship| sheep)", "SSP scholarship"),
                (r"ssb scholarship", "SSP scholarship"),
                (r"ssp (?:scholar|schollar)ship", "SSP scholarship"),
            ]
            out = text
            for pat, repl in replacements:
                out = re.sub(pat, repl, out, flags=re.IGNORECASE)
            return out
        except Exception:
            return text
    
    def detect_language(self, audio_file_path):
        """
        Detect the language of the audio using Whisper
        Returns language code (en, hi, kn, etc.)
        """
        if not self.whisper_model:
            logger.warning("Whisper model not available, defaulting to English")
            return 'en'  # Default to English if model not loaded
        # Map Whisper language codes to our language codes
        language_mapping = {
            'en': 'en',
            'hi': 'hi',
            'kn': 'kn',
            'ta': 'ta',
            'te': 'te',
            'bn': 'bn',
            'gu': 'gu',
            'mr': 'mr',
            'pa': 'pa',
            'kannada': 'kn',  # Alternative name
            'hindi': 'hi',    # Alternative name
            'tamil': 'ta',    # Alternative name
            'telugu': 'te',   # Alternative name
            'bengali': 'bn',  # Alternative name
            'gujarati': 'gu', # Alternative name
            'marathi': 'mr',  # Alternative name
            'punjabi': 'pa',  # Alternative name
        }

        try:
            # Check if file exists
            if not os.path.exists(audio_file_path):
                logger.error(f"Audio file not found for language detection: {audio_file_path}")
                return 'en'

            # Load and transcribe audio to detect language
            result = self.whisper_model.transcribe(
                audio_file_path,
                language=None,
                fp16=False,
                verbose=False
            )
            detected_language = result.get('language', 'en')

            mapped_language = language_mapping.get(detected_language, 'en')
            logger.info(f"Detected language: {detected_language} -> {mapped_language}")
            return mapped_language
        except (FileNotFoundError, OSError) as e:
            # Common on Windows when ffmpeg is not installed or not in PATH
            logger.error(
                f"Language detection failed (external binary missing): {e}. "
                "ffmpeg is required by Whisper for audio processing. Please install ffmpeg and ensure it's available in your PATH."
            )

            # Try torchaudio fallback (avoid ffmpeg)
            try:
                logger.info('Attempting torchaudio fallback for language detection')
                tmp = self._torchaudio_resave_to_wav(audio_file_path)
                if tmp:
                    try:
                        result = self.whisper_model.transcribe(tmp, language=None, fp16=False, verbose=False)
                        detected_language = result.get('language', 'en')
                        mapped_language = language_mapping.get(detected_language, 'en')
                        logger.info(f"Detected language via torchaudio fallback: {detected_language} -> {mapped_language}")
                        return mapped_language
                    finally:
                        try:
                            os.unlink(tmp)
                        except Exception:
                            pass
            except Exception as e2:
                logger.exception(f"Torchaudio fallback for language detection failed: {e2}")

            return 'en'
        except Exception as e:
            logger.error(f"Language detection failed: {e}")
            return 'en'
    
    def speech_to_text(self, audio_file_path, language=None):
        """
        Convert speech to text using Whisper
        Args:
            audio_file_path: Path to the audio file
            language: Optional language code for better accuracy
        Returns:
            dict with 'text', 'language', and 'confidence'
        """
        if not self.whisper_model:
            logger.warning("Whisper model not available, using fallback")
            return {
                'text': 'Voice input received (Whisper not available)',
                'language': 'en',
                'confidence': 0.5,
                'error': 'Whisper model not loaded'
            }
        
        try:
            # Check if file exists
            if not os.path.exists(audio_file_path):
                logger.error(f"Audio file not found: {audio_file_path}")
                return {
                    'text': '',
                    'language': 'en',
                    'confidence': 0.0,
                    'error': f'Audio file not found: {audio_file_path}'
                }

            # Single-pass transcription (let Whisper auto-detect language when not provided)
            result = self.whisper_model.transcribe(
                audio_file_path,
                language=language,  # None => auto-detect
                fp16=False,          # Use fp32 for better compatibility
                verbose=False,       # Reduce output verbosity
                without_timestamps=True,
                temperature=0.0,
                beam_size=5,
                best_of=5,
                condition_on_previous_text=False,
                initial_prompt=self._domain_initial_prompt(language or 'en')
            )

            # Clean up the text
            text = result['text'].strip() if result.get('text') else ''
            detected_lang = result.get('language', language or 'en')

            return {
                'text': text,
                'language': detected_lang or 'en',
                'confidence': 0.9,  # Whisper doesn't provide confidence scores directly
                'error': None
            }
        except (FileNotFoundError, OSError) as e:
            # Likely external binary (ffmpeg) missing — attempt torchaudio fallback
            logger.error(
                f"Speech to text conversion failed (external binary missing): {e}. "
                "ffmpeg is required by Whisper for audio processing. Please install ffmpeg and ensure it's available in your PATH."
            )

            # Try torchaudio-only fallback (resave to WAV and transcribe) to support offline on local machine
            try:
                logger.info('Attempting torchaudio fallback for speech_to_text')
                tmp = self._torchaudio_resave_to_wav(audio_file_path)
                if tmp:
                    try:
                        # Re-run transcription on the WAV produced
                        result = self.whisper_model.transcribe(
                            tmp,
                            language=language,
                            fp16=False,
                            verbose=False,
                            without_timestamps=True,
                            temperature=0.0,
                            beam_size=5,
                            best_of=5,
                            condition_on_previous_text=False,
                            initial_prompt=self._domain_initial_prompt(language or 'en')
                        )
                        text = result.get('text', '').strip() if result.get('text') else ''
                        return {
                            'text': text,
                            'language': language or 'en',
                            'confidence': 0.9,
                            'error': None
                        }
                    finally:
                        try:
                            os.unlink(tmp)
                        except Exception:
                            pass
            except Exception as e2:
                logger.exception(f"Torchaudio fallback for speech_to_text failed: {e2}")

            return {
                'text': '',
                'language': (language or 'en'),
                'confidence': 0.0,
                'error': 'ffmpeg not found: please install ffmpeg and add to PATH'
            }
        except Exception as e:
            logger.error(f"Speech to text conversion failed: {e}")
            return {
                'text': '',
                'language': (language or 'en'),
                'confidence': 0.0,
                'error': str(e)
            }

    def _torchaudio_resave_to_wav(self, audio_file_path, target_sr: int = 16000):
        """
        Try to load the audio file using torchaudio and resave to a WAV file at target sampling rate.
        Returns path to the temp WAV file or None on failure.
        """
        try:
            if not os.path.exists(audio_file_path):
                logger.error(f"Audio file not found for torchaudio fallback: {audio_file_path}")
                return None

            # Try to load using torchaudio
            waveform, sr = torchaudio.load(audio_file_path)

            # If multi-channel, convert to mono by averaging
            if waveform.size(0) > 1:
                waveform = torch.mean(waveform, dim=0, keepdim=True)

            # Resample if needed
            if sr != target_sr:
                try:
                    resampler = torchaudio.transforms.Resample(orig_freq=sr, new_freq=target_sr)
                    waveform = resampler(waveform)
                    sr = target_sr
                except Exception:
                    logger.exception('Failed to resample audio with torchaudio')

            # Write to temporary WAV file (16-bit PCM)
            tmp_fd, tmp_path = tempfile.mkstemp(suffix='.wav')
            os.close(tmp_fd)
            # torchaudio.save expects shape [channels, time]
            torchaudio.save(tmp_path, waveform, sr, encoding='PCM_S', bits_per_sample=16)
            logger.info(f"Saved torchaudio-resampled WAV to {tmp_path}")
            return tmp_path
        except Exception as e:
            logger.exception(f"torchaudio fallback failed to load/save audio: {e}")
            return None

    def _prepare_audio_for_stt(self, audio_file_path: str, max_seconds: int = 30):
        """
        Optionally trim long audio for faster processing. Returns a path to use for STT.
        If trimming is not needed or fails, returns the original path.
        """
        try:
            if max_seconds is None or max_seconds <= 0:
                return audio_file_path

            if not os.path.exists(audio_file_path):
                return audio_file_path

            # Load with torchaudio to inspect duration
            waveform, sr = torchaudio.load(audio_file_path)
            num_samples = waveform.shape[-1]
            duration = num_samples / float(sr)

            if duration <= max_seconds:
                return audio_file_path

            # Trim to max_seconds
            max_samples = int(max_seconds * sr)
            trimmed = waveform[..., :max_samples]

            tmp_fd, tmp_path = tempfile.mkstemp(suffix='.wav')
            os.close(tmp_fd)
            torchaudio.save(tmp_path, trimmed, sr, encoding='PCM_S', bits_per_sample=16)
            logger.info(f"Trimmed audio from {duration:.2f}s to {max_seconds}s for faster STT: {tmp_path}")
            return tmp_path
        except Exception:
            # Best-effort; if anything fails, use original
            return audio_file_path
    
    def text_to_speech_gtts(self, text, language='en', slow=False):
        """
        Convert text to speech using Google Text-to-Speech
        Args:
            text: Text to convert to speech
            language: Language code (en, hi, kn, etc.)
            slow: Whether to speak slowly
        Returns:
            bytes: Audio data in MP3 format
        """
        try:
            # Map our language codes to gTTS language codes
            gtts_language_mapping = {
                'en': 'en',
                'hi': 'hi',
                'kn': 'kn',
                'ta': 'ta',
                'te': 'te',
                'bn': 'bn',
                'gu': 'gu',
                'mr': 'mr',
                'pa': 'pa',
            }
            
            gtts_lang = gtts_language_mapping.get(language, 'en')
            
            # Create gTTS object
            tts = gTTS(text=text, lang=gtts_lang, slow=slow)
            
            # Save to bytes
            audio_buffer = io.BytesIO()
            tts.write_to_fp(audio_buffer)
            audio_buffer.seek(0)
            
            return audio_buffer.getvalue()
        except Exception as e:
            logger.error(f"gTTS conversion failed: {e}")
            return None
    
    def text_to_speech_pyttsx3(self, text, language='en'):
        """
        Convert text to speech using pyttsx3 (offline)
        Args:
            text: Text to convert to speech
            language: Language code (limited support)
        Returns:
            bytes: Audio data in WAV format
        """
        try:
            # Create a fresh engine per call to avoid thread-safety issues
            import platform
            try:
                if platform.system() == "Windows":
                    engine = pyttsx3.init(driverName='sapi5')
                else:
                    engine = pyttsx3.init()
            except Exception:
                # Fallback to cached engine if init fails
                engine = self._get_tts_engine()
                if not engine:
                    return None
            
            # Save to temporary file
            with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as temp_file:
                temp_path = temp_file.name
            
            # Configure engine for the specific file
            engine.save_to_file(text, temp_path)
            engine.runAndWait()
            try:
                engine.stop()
            except Exception:
                pass
            
            # Read the generated audio file
            with open(temp_path, 'rb') as f:
                audio_data = f.read()
            
            # Clean up temporary file
            os.unlink(temp_path)
            
            return audio_data
        except Exception as e:
            logger.error(f"pyttsx3 conversion failed: {e}")
            return None
    
    def text_to_speech(self, text, language='en', use_gtts=True):
        """
        Convert text to speech using the preferred method
        Args:
            text: Text to convert to speech
            language: Language code
            use_gtts: Whether to use gTTS (requires internet) or pyttsx3 (offline)
        Returns:
            dict with 'audio_data', 'format', and 'error'
        """
        try:
            if use_gtts:
                # Try gTTS first (better quality, requires internet)
                audio_data = self.text_to_speech_gtts(text, language)
                if audio_data:
                    return {
                        'audio_data': base64.b64encode(audio_data).decode('utf-8'),
                        'format': 'mp3',
                        'error': None
                    }
            
            # Fallback to pyttsx3 (offline, lower quality)
            audio_data = self.text_to_speech_pyttsx3(text, language)
            if audio_data:
                return {
                    'audio_data': base64.b64encode(audio_data).decode('utf-8'),
                    'format': 'wav',
                    'error': None
                }
            
            return {
                'audio_data': None,
                'format': None,
                'error': 'Failed to generate speech'
            }
        except Exception as e:
            logger.error(f"Text to speech conversion failed: {e}")
            return {
                'audio_data': None,
                'format': None,
                'error': str(e)
            }
    
    def process_voice_input(self, audio_file_path, preferred_language: str = None):
        """
        Process voice input: convert speech to text and detect language
        Args:
            audio_file_path: Path to the audio file
            preferred_language: Optional language code hint/lock (e.g., 'en', 'hi'). If provided, we force Whisper to use this.
        Returns:
            dict with transcription results
        """
        try:
            # Check if Whisper model is available
            if not self.whisper_model:
                logger.warning("Whisper model not available, using fallback")
                return self._fallback_voice_processing(audio_file_path)

            # Optionally trim long audio for faster response
            use_path = self._prepare_audio_for_stt(audio_file_path, max_seconds=30)
            try:
                # If a preferred language is given, lock to it
                lang = (preferred_language or '').strip().lower() or None
                if lang in ('en', 'kn'):
                    stt = self.speech_to_text(use_path, language=lang)
                    if stt.get('error'):
                        logger.warning(f"Whisper failed: {stt['error']}, using fallback")
                        return self._fallback_voice_processing(audio_file_path)
                    clean_text = self._apply_domain_corrections(lang, stt['text'])
                    return {
                        'success': True,
                        'text': clean_text,
                        'language': lang,
                        'confidence': stt['confidence'],
                        'error': stt.get('error')
                    }

                # Otherwise constrain detection to English vs Kannada by running both and choosing heuristically
                def _kannada_ratio(text: str) -> float:
                    if not text:
                        return 0.0
                    total = len(text)
                    kn = sum(1 for ch in text if '\u0C80' <= ch <= '\u0CFF')
                    return (kn / total) if total else 0.0

                en_res = self.speech_to_text(use_path, language='en')
                kn_res = self.speech_to_text(use_path, language='kn')

                # Prefer the variant with more Kannada script when significant; else English
                en_text = (en_res.get('text') or '').strip()
                kn_text = (kn_res.get('text') or '').strip()
                en_kn_ratio = _kannada_ratio(en_text)
                kn_kn_ratio = _kannada_ratio(kn_text)

                # Basic selection logic
                if kn_kn_ratio >= max(en_kn_ratio, 0.2):
                    chosen = ('kn', kn_res)
                else:
                    chosen = ('en', en_res)

                lang_out, stt = chosen
                if stt.get('error'):
                    logger.warning(f"Whisper constrained detect failed ({lang_out}): {stt['error']}, using fallback")
                    return self._fallback_voice_processing(audio_file_path)

                clean_text = self._apply_domain_corrections(lang_out, stt.get('text', ''))
                return {
                    'success': True,
                    'text': clean_text,
                    'language': lang_out,
                    'confidence': stt.get('confidence', 0.8),
                    'error': stt.get('error')
                }
            finally:
                # Clean up trimmed temp file if any
                if use_path and use_path != audio_file_path:
                    try:
                        os.unlink(use_path)
                    except Exception:
                        pass
        except Exception as e:
            logger.error(f"Voice input processing failed: {e}")
            return self._fallback_voice_processing(audio_file_path)
    
    def _fallback_voice_processing(self, audio_file_path):
        """
        Fallback voice processing when Whisper is not available
        This is a simple implementation for testing purposes
        """
        try:
            # For now, return a placeholder response
            # In a real implementation, you might use other STT services
            logger.info("Using fallback voice processing")
            return {
                'success': True,
                'text': 'Voice input received (Whisper not available)',
                'language': 'en',
                'confidence': 0.5,
                'error': None
            }
        except Exception as e:
            logger.error(f"Fallback voice processing failed: {e}")
            return {
                'success': False,
                'text': '',
                'language': 'en',
                'confidence': 0.0,
                'error': str(e)
            }
    
    def generate_voice_response(self, text, language='en', use_gtts=True):
        """
        Generate voice response for the given text
        Args:
            text: Text to convert to speech
            language: Language code
            use_gtts: Whether to use gTTS or pyttsx3
        Returns:
            dict with audio response
        """
        try:
            result = self.text_to_speech(text, language, use_gtts)
            
            return {
                'success': result['error'] is None,
                'audio_data': result['audio_data'],
                'format': result['format'],
                'error': result['error']
            }
        except Exception as e:
            logger.error(f"Voice response generation failed: {e}")
            return {
                'success': False,
                'audio_data': None,
                'format': None,
                'error': str(e)
            }


# Global instance
voice_processor = VoiceProcessor()
