"""
Chatbot logic for processing user queries and returning relevant scheme information
Supports multiple languages and intelligent query processing
"""

import re
import logging
from typing import List, Dict, Optional, Tuple
from datetime import datetime
from .models import GovernmentScheme, ChatSession, ChatMessage
from .voice_processing import voice_processor
import json
import os
import threading

logger = logging.getLogger(__name__)
from .gemini_client import gemini_enhance_response, gemini_is_greeting, gemini_classify_intent
from .web_scraper import GovernmentPortalScraper


class GovernmentChatbot:
    """Main chatbot class for processing government scheme queries"""
    
    def __init__(self):
        self.language = 'en'
        self.session_id = None
        self.session = None
    
    def set_language(self, language: str):
        """Set the language for responses"""
        self.language = language
    
    def set_session(self, session_id: str):
        """Set the current chat session"""
        self.session_id = session_id
        try:
            self.session = ChatSession.objects.get(session_id=session_id)
        except ChatSession.DoesNotExist:
            self.session = ChatSession.objects.create(
                session_id=session_id,
                language=self.language
            )
    
    def process_query(self, query: str, language: str = 'en') -> Dict:
        """
        Process user query and return relevant scheme information
        Args:
            query: User's query text
            language: Language of the query
        Returns:
            dict with response information
        """
        try:
            self.set_language(language)
            # Initialize to avoid UnboundLocalError
            intent = 'unknown'
            keywords: List[str] = []
            entities: Dict = {}
            relevant_schemes: List[Dict] = []
            
            # Log user message
            if self.session:
                ChatMessage.objects.create(
                    session=self.session,
                    message_type='user',
                    text_content=query,
                    language=language
                )
            
            # Classify intent (timeboxed) with regex sector/greeting fallback
            intent_info = self._classify_intent(query)
            intent = intent_info.get('intent', 'unknown') if intent_info else 'unknown'

            # 1) Greeting
            if intent == 'greeting' or self._classify_greeting(query) is True:
                resp_text = "Hey! I am your government scheme chatbot. How can I help you today?"
                response = {
                    'text': resp_text,
                    'confidence': 0.9,
                    'intent': 'greeting',
                    'scheme_count': 0
                }
                relevant_schemes = []
                keywords = []
                intent = 'greeting'

            # 2) Sector query
            elif intent == 'sector_query':
                sector = (intent_info.get('sector') if intent_info else '') or ''
                detected_entities = self._extract_entities(query)
                if not sector and detected_entities.get('sectors'):
                    sector = detected_entities['sectors'][0]
                entities = {'sectors': [sector]} if sector else detected_entities
                keywords = []
                relevant_schemes = self._search_schemes(query, keywords, entities, 'sector_specific')
                if relevant_schemes:
                    # Normalize sector label for display
                    sector_label = sector.replace('_', ' ').title() if sector else 'selected sector'
                    titles = [s.get('title','').strip() for s in relevant_schemes[:5] if s.get('title')]
                    list_str = ", ".join([t for t in titles if t])
                    resp_text = f"Here are some government schemes related to {sector_label}: " + (list_str if list_str else '')
                    response = {
                        'text': resp_text.strip(),
                        'confidence': 0.8,
                        'intent': 'sector_query',
                        'scheme_count': len(relevant_schemes)
                    }
                    intent = 'sector_query'
                else:
                    resp_text = self._get_no_results_response('general_query', language)
                    response = {
                        'text': resp_text,
                        'confidence': 0.6,
                        'intent': 'unknown',
                        'scheme_count': 0
                    }

            # 3) Scheme details query
            elif intent == 'scheme_query':
                scheme_name = (intent_info.get('scheme_name') if intent_info else '') or ''
                # Prefer exact title match via ORM when scheme_name provided
                s_dict = None
                if scheme_name:
                    try:
                        from django.db.models import Q
                        obj = GovernmentScheme.objects.filter(title__iexact=scheme_name).first()
                        if not obj:
                            # Try startswith or contains as a close fallback
                            obj = GovernmentScheme.objects.filter(Q(title__istartswith=scheme_name) | Q(title__icontains=scheme_name)).order_by('id').first()
                        if obj:
                            s_dict = {
                                '_id': f'pg:{obj.id}',
                                'title': obj.title or '',
                                'description': (obj.description or ''),
                                'short_description': (obj.description or ''),
                                'sector': (obj.sector.name if getattr(obj, 'sector', None) else ''),
                                'department': obj.department or '',
                                'eligibility_criteria': obj.eligibility_criteria or '',
                                'benefits': obj.benefits or '',
                                # application_process not in model; keep empty
                                'application_process': '',
                                'application_link': obj.application_link or '',
                                'last_date': str(obj.last_date) if obj.last_date else '',
                                'source_url': obj.application_link or '',
                            }
                    except Exception:
                        s_dict = None
                if not s_dict:
                    # Fallback to existing search pipeline
                    keywords = [scheme_name] if scheme_name else self._extract_keywords(query)
                    entities = {}
                    relevant_schemes = self._search_schemes(query, keywords, entities, 'get_info')
                    s_dict = relevant_schemes[0] if relevant_schemes else None

                if s_dict:
                    # Ensure keywords reflects scheme
                    if not keywords:
                        keywords = [scheme_name] if scheme_name else []
                    title = (s_dict.get('title') or scheme_name).strip()
                    objective = s_dict.get('short_description') or s_dict.get('description') or ''
                    eligibility = s_dict.get('eligibility_criteria') or ''
                    benefits = s_dict.get('benefits') or ''
                    app_proc = s_dict.get('application_process') or ''
                    last_date = s_dict.get('last_date') or ''
                    website = s_dict.get('application_link') or s_dict.get('source_url') or ''
                    if not website:
                        kp = self._known_portal_for_scheme(title)
                        if kp:
                            website = kp
                    resp_lines = [
                        f"Here are the details for the {title} scheme:",
                    ]
                    if objective:
                        resp_lines.append(f"Objective: {objective}")
                    if eligibility:
                        resp_lines.append(f"Eligibility: {eligibility}")
                    if benefits:
                        resp_lines.append(f"Benefits: {benefits}")
                    if app_proc:
                        resp_lines.append(f"Application procedure: {app_proc}")
                    if last_date:
                        resp_lines.append(f"Last date: {last_date}")
                    if website:
                        resp_lines.append(f"Official website: {website}")
                    resp_text = "\n".join(resp_lines)
                    response = {
                        'text': resp_text,
                        'confidence': 0.85,
                        'intent': 'scheme_query',
                        'scheme_count': 1
                    }
                    relevant_schemes = [s_dict]
                    intent = 'scheme_query'
                else:
                    resp_text = self._get_no_results_response('general_query', language)
                    response = {
                        'text': resp_text,
                        'confidence': 0.6,
                        'intent': 'unknown',
                        'scheme_count': 0
                    }

            # 4) Application general (where/how to apply, register, status, documents)
            elif intent == 'application_general':
                # 0) Try direct Gemini answer for the exact question (timeboxed)
                try:
                    from .gemini_client import gemini_answer
                    holder = {'text': None}
                    def _ans():
                        try:
                            holder['text'] = gemini_answer(query)
                        except Exception:
                            holder['text'] = None
                    t = threading.Thread(target=_ans, daemon=True)
                    t.start()
                    try:
                        timeout = float(os.environ.get('GEMINI_DIRECT_ANSWER_TIMEOUT', '1.8'))
                    except Exception:
                        timeout = 1.8
                    t.join(timeout=timeout)
                    if not t.is_alive() and holder['text']:
                        response = {
                            'text': holder['text'],
                            'confidence': 0.8,
                            'intent': 'application_general',
                            'scheme_count': 0
                        }
                        relevant_schemes = []
                        keywords = []
                        return {
                            'success': True,
                            'response': response,
                            'schemes': [],
                            'intent': 'application_general',
                            'keywords': keywords,
                            'language': language
                        }
                except Exception:
                    pass
                # If Gemini extracted a specific scheme name, use it directly
                extracted_scheme = (intent_info.get('scheme_name') if intent_info else '') or ''
                scheme_obj = None
                if extracted_scheme:
                    try:
                        from django.db.models import Q
                        scheme_obj = GovernmentScheme.objects.filter(title__iexact=extracted_scheme).first()
                        if not scheme_obj:
                            scheme_obj = GovernmentScheme.objects.filter(Q(title__istartswith=extracted_scheme) | Q(title__icontains=extracted_scheme)).order_by('id').first()
                    except Exception:
                        scheme_obj = None
                # Else, try to resolve a recent scheme from conversation context
                if scheme_obj is None:
                    scheme_obj = self._get_last_scheme_from_session()
                if scheme_obj is not None:
                    title = (scheme_obj.title or '').strip()
                    link = (scheme_obj.application_link or '').strip()
                    if not link:
                        kp = self._known_portal_for_scheme(title)
                        if kp:
                            link = kp
                    # Try timeboxed scraper fallback to extract application process
                    proc_text = None
                    if link:
                        try:
                            holder = {'proc': None}
                            def _scrape_job():
                                try:
                                    scraper = GovernmentPortalScraper()
                                    data = scraper._scrape_scheme_page(link)
                                    if data:
                                        p = (data.get('application_process') or '').strip()
                                        if p and 'Please visit official website' not in p:
                                            holder['proc'] = p
                                except Exception:
                                    holder['proc'] = None
                            t2 = threading.Thread(target=_scrape_job, daemon=True)
                            t2.start()
                            try:
                                scrape_timeout = float(os.environ.get('SCRAPER_FALLBACK_TIMEOUT', '3.5'))
                            except Exception:
                                scrape_timeout = 3.5
                            t2.join(timeout=scrape_timeout)
                            if not t2.is_alive() and holder['proc']:
                                proc_text = holder['proc']
                        except Exception:
                            proc_text = None
                    # Build response with best available info
                    if proc_text:
                        resp_text = f"Application procedure for {title}:\n{proc_text}\n\nOfficial portal: {link if link else 'N/A'}"
                    elif link:
                        resp_text = f"You can apply for the {title} on the official portal: {link}."
                    else:
                        # Application process not explicitly stored; provide general guidance fallback
                        resp_text = f"Currently, I don’t have the updated application process for {title}. Please check the official portal for the latest details."
                    response = {
                        'text': resp_text,
                        'confidence': 0.85,
                        'intent': 'application_general',
                        'scheme_count': 1
                    }
                    relevant_schemes = [{
                        '_id': f'pg:{scheme_obj.id}',
                        'title': scheme_obj.title or ''
                    }]
                else:
                    # If no scheme_name and user clearly asked how to apply/register, ask to specify scheme
                    ql = (query or '').lower()
                    apply_patterns = [
                        'how to apply','apply for','application process','registration','where can i apply',
                        'how to register','application form','apply online','portal link','submit application'
                    ]
                    if any(p in ql for p in apply_patterns):
                        resp_text = "Please specify which scheme you want to apply for, so I can guide you with the correct application process."
                        response = {
                            'text': resp_text,
                            'confidence': 0.75,
                            'intent': 'application_general',
                            'scheme_count': 0
                        }
                        relevant_schemes = []
                    else:
                    # Try sector context
                        last_sector = self._get_last_sector_from_session()
                        if last_sector:
                        # Provide sector-level guidance with an example portal (SSP as example)
                            resp_text = (
                                "You can apply for these schemes on their respective official portals. "
                                "For example, the SSP Scholarship portal is https://ssp.karnataka.gov.in/. "
                                "Visit the official sites of other schemes for details."
                            )
                            response = {
                                'text': resp_text,
                                'confidence': 0.75,
                                'intent': 'application_general',
                                'scheme_count': 0
                            }
                            relevant_schemes = []
                        else:
                            resp_text = self._get_no_results_response('general_query', language)
                            response = {
                                'text': resp_text,
                                'confidence': 0.6,
                                'intent': 'unknown',
                                'scheme_count': 0
                            }

            # 5) Application date query
            elif intent == 'application_date_query':
                scheme_name = (intent_info.get('scheme_name') if intent_info else '') or ''
                keywords = [scheme_name] if scheme_name else self._extract_keywords(query)
                entities = {}
                relevant_schemes = self._search_schemes(query, keywords, entities, 'application')
                if relevant_schemes:
                    s = relevant_schemes[0]
                    title = s.get('title','').strip() or scheme_name
                    last_date = (s.get('last_date') or '').strip()
                    if last_date:
                        resp_text = f"The last date to apply for {title} is {last_date}."
                    else:
                        resp_text = f"Currently, I don’t have the updated application date for {title}. Please check the official portal for the latest information."
                    response = {
                        'text': resp_text,
                        'confidence': 0.8,
                        'intent': 'application_date_query',
                        'scheme_count': 1
                    }
                    intent = 'application_date_query'
                else:
                    title = scheme_name or 'the scheme you mentioned'
                    resp_text = f"Currently, I don’t have the updated application date for {title}. Please check the official portal for the latest information."
                    response = {
                        'text': resp_text,
                        'confidence': 0.6,
                        'intent': 'application_date_query',
                        'scheme_count': 0
                    }

            # 6) Unknown or default
            else:
                intent = 'unknown'
                keywords = []
                relevant_schemes = []
                resp_text = "I couldn't find any schemes matching your query. Please try rephrasing your question or ask about a specific sector like agriculture, health, education, or employment."
                response = {
                    'text': resp_text,
                    'confidence': 0.8,
                    'intent': intent,
                    'scheme_count': 0
                }
            
            # Log bot response
            if self.session:
                ChatMessage.objects.create(
                    session=self.session,
                    message_type='bot',
                    text_content=response['text'],
                    language=language,
                    related_schemes=[str(scheme.get('_id', '')) for scheme in relevant_schemes[:3]],
                    confidence_score=response.get('confidence', 0.8)
                )
            
            return {
                'success': True,
                'response': response,
                'schemes': [self._format_scheme(scheme) for scheme in relevant_schemes[:5]],
                'intent': intent,
                'keywords': keywords,
                'language': language
            }
            
        except Exception as e:
            logger.error(f"Error processing query: {e}")
            return {
                'success': False,
                'error': str(e),
                'response': {
                    'text': self._get_error_response(language),
                    'confidence': 0.0,
                    'intent': 'error',
                    'scheme_count': 0
                }
            }
    
    def process_voice_query(self, audio_file_path: str, use_gtts: bool = True, preferred_language: Optional[str] = None, include_audio: bool = True) -> Dict: # 
        """
        Process voice query: convert speech to text and process
        Args:
            audio_file_path: Path to the audio file
            use_gtts: Boolean to control usage of gTTS (online) or pyttsx3 (offline)
        Returns:
            dict with response and audio
        """
        try:
            # Convert speech to text (force preferred language if provided)
            stt_result = voice_processor.process_voice_input(audio_file_path, preferred_language=preferred_language)
            
            if not stt_result['success']:
                return {
                    'success': False,
                    'error': stt_result['error'],
                    'response': {
                        'text': self._get_error_response('en'),
                        'confidence': 0.0,
                        'intent': 'error',
                        'scheme_count': 0
                    }
                }
            
            # Process the text query
            query_result = self.process_query(
                stt_result['text'], 
                stt_result['language']
            )
            
            if not query_result['success']:
                return query_result
            
            # Generate voice response (timeboxed to 6s). Prefer gTTS/mp3 when requested
            voice_result = None
            if include_audio:
                try:
                    import threading
                    holder = {'val': None}
                    def _tts_job():
                        try:
                            holder['val'] = voice_processor.generate_voice_response(
                                query_result['response']['text'],
                                query_result['language'],
                                use_gtts=use_gtts
                            )
                        except Exception:
                            holder['val'] = None
                    t = threading.Thread(target=_tts_job, daemon=True)
                    t.start()
                    t.join(timeout=6.0)
                    if not t.is_alive():
                        voice_result = holder['val']
                    else:
                        logger.warning('Voice TTS timed out (>6s); returning without audio')
                except Exception:
                    voice_result = None
            if include_audio and voice_result is None and query_result['response'].get('text'):
                logger.info('No voice_result generated for voice query; check TTS logs above')
            
            return {
                'success': True,
                'transcribed_text': stt_result['text'],
                'text_response': query_result['response']['text'],
                'audio_response': voice_result,
                'language': query_result['language'],
                'schemes': query_result['schemes'],
                'confidence': query_result['response'].get('confidence', 0.8)
            }
            
        except Exception as e:
            logger.error(f"Error processing voice query: {e}")
            return {
                'success': False,
                'error': str(e),
                'response': {
                    'text': self._get_error_response('en'),
                    'confidence': 0.0,
                    'intent': 'error',
                    'scheme_count': 0
                }
            }
    
    def _analyze_intent(self, query: str) -> str:
        """Analyze user intent from the query"""
        query_lower = query.lower()
        
        # Intent patterns (English and Kannada)
        intent_patterns = {
            'search_scheme': [
                r'scheme.*for',
                r'program.*for',
                r'yojana.*for',
                r'benefit.*for',
                r'help.*with',
                r'support.*for',
                # Kannada patterns
                r'ಯೋಜನೆ',
                r'ಕಾರ್ಯಕ್ರಮ',
                r'ಲಾಭ',
                r'ಸಹಾಯ',
                r'ಬೆಂಬಲ'
            ],
            'get_info': [
                r'what.*is',
                r'tell.*about',
                r'information.*about',
                r'details.*of',
                r'explain',
                # Kannada patterns
                r'ಏನು',
                r'ಹೇಳಿ',
                r'ಮಾಹಿತಿ',
                r'ವಿವರ',
                r'ವಿವರಿಸಿ'
            ],
            'eligibility': [
                r'eligible',
                r'qualify',
                r'criteria',
                r'requirements',
                r'who.*can.*apply',
                # Kannada patterns
                r'ಅರ್ಹತೆ',
                r'ಅರ್ಹ',
                r'ನಿಯಮ',
                r'ಅವಶ್ಯಕತೆ',
                r'ಯಾರು.*ಅರ್ಜಿ'
            ],
            'application': [
                r'how.*to.*apply',
                r'apply.*for',
                r'application.*process',
                r'where.*to.*apply',
                r'documents.*required',
                # Kannada patterns
                r'ಎಲ್ಲಿ.*ಅರ್ಜಿ',
                r'ಅರ್ಜಿ.*ಹಾಕಿ',
                r'ಅರ್ಜಿ.*ಪ್ರಕ್ರಿಯೆ',
                r'ಎಲ್ಲಿ.*ಅರ್ಜಿ',
                r'ದಾಖಲೆ.*ಅವಶ್ಯಕ'
            ],
            'benefits': [
                r'benefits',
                r'advantages',
                r'what.*do.*i.*get',
                r'assistance',
                r'help.*provided',
                # Kannada patterns
                r'ಲಾಭ',
                r'ಅನುಕೂಲ',
                r'ಏನು.*ಸಿಗುತ್ತದೆ',
                r'ಸಹಾಯ',
                r'ಬೆಂಬಲ.*ನೀಡುತ್ತಾರೆ'
            ],
            'sector_specific': [
                r'agriculture',
                r'health',
                r'education',
                r'employment',
                r'farmer',
                r'student',
                r'job',
                # Kannada patterns
                r'ಕೃಷಿ',
                r'ಆರೋಗ್ಯ',
                r'ಶಿಕ್ಷಣ',
                r'ಉದ್ಯೋಗ',
                r'ರೈತ',
                r'ವಿದ್ಯಾರ್ಥಿ',
                r'ಕೆಲಸ'
            ],
            'greeting': [
                r'hello',
                r'hi',
                r'good.*morning',
                r'good.*afternoon',
                r'good.*evening',
                # Kannada patterns
                r'ನಮಸ್ಕಾರ',
                r'ಹಲೋ',
                r'ಶುಭ.*ಬೆಳಿಗ್ಗೆ',
                r'ಶುಭ.*ಮಧ್ಯಾಹ್ನ',
                r'ಶುಭ.*ಸಂಜೆ'
            ],
            'help': [
                r'help',
                r'what.*can.*you.*do',
                r'how.*to.*use',
                r'commands',
                # Kannada patterns
                r'ಸಹಾಯ',
                r'ಏನು.*ಮಾಡಬಹುದು',
                r'ಹೇಗೆ.*ಬಳಸುವುದು',
                r'ಆಜ್ಞೆಗಳು'
            ]
        }
        
        for intent, patterns in intent_patterns.items():
            for pattern in patterns:
                if re.search(pattern, query_lower):
                    return intent
        
        return 'general_query'

    def _get_last_scheme_from_session(self):
        try:
            if not self.session:
                return None
            msgs = list(ChatMessage.objects.filter(session=self.session).order_by('-timestamp')[:30])
            for m in msgs:
                try:
                    rel = m.related_schemes or []
                    if not rel:
                        continue
                    # Expect IDs like 'pg:123' where 123 is Django ID
                    for sid in rel:
                        if isinstance(sid, str) and sid.startswith('pg:'):
                            num = sid.split(':',1)[1]
                            try:
                                from .models import GovernmentScheme
                                return GovernmentScheme.objects.filter(id=int(num)).first()
                            except Exception:
                                continue
                except Exception:
                    continue
            return None
        except Exception:
            return None

    def _known_portal_for_scheme(self, title: str) -> Optional[str]:
        try:
            t = (title or '').lower()
            candidates = [
                ('pradhan mantri kisan samman nidhi', 'https://pmkisan.gov.in/'),
                ('pm-kisan', 'https://pmkisan.gov.in/'),
                ('pm kisan', 'https://pmkisan.gov.in/'),
                ('ayushman bharat', 'https://pmjay.gov.in/'),
            ]
            for key, url in candidates:
                if key in t:
                    return url
            return None
        except Exception:
            return None

    def _get_last_sector_from_session(self) -> Optional[str]:
        try:
            if not self.session:
                return None
            msgs = list(ChatMessage.objects.filter(session=self.session).order_by('-timestamp')[:30])
            for m in msgs:
                if m.message_type == 'user' and (m.text_content or '').strip():
                    entities = self._extract_entities(m.text_content)
                    if entities.get('sectors'):
                        return entities['sectors'][0]
            return None
        except Exception:
            return None

    def _classify_intent(self, query: str) -> Optional[Dict[str, str]]:
        try:
            q = (query or '').strip()
            if not q:
                return None
            holder = {'val': None}
            def _job():
                try:
                    holder['val'] = gemini_classify_intent(q)
                except Exception:
                    holder['val'] = None
            t = threading.Thread(target=_job, daemon=True)
            t.start()
            try:
                timeout = float(os.environ.get('INTENT_CLASSIFY_TIMEOUT', '1.2'))
            except Exception:
                timeout = 1.2
            t.join(timeout=timeout)
            if t.is_alive():
                pass
            res = holder['val']
            if res:
                return res
            # Fallback heuristics prioritizing specific scheme detection, then date, then sector
            ql = q.lower()
            # Try to detect a specific scheme name from DB
            scheme_name = self._detect_scheme_name_from_text(q)
            apply_words = re.search(r"(how\s*to\s*apply|apply\s*for|application\s*process|registration|where\s*can\s*i\s*apply|how\s*to\s*register|application\s*form|apply\s*online|portal\s*link|submit\s*application|documents\s*required|required\s*documents|what\s*documents|documents\s*needed)", ql)
            if scheme_name:
                if apply_words:
                    return {'intent': 'application_general', 'sector': '', 'scheme_name': scheme_name}
                return {'intent': 'scheme_query', 'sector': '', 'scheme_name': scheme_name}
            # Sector fallback
            sectors = {
                'agriculture': ['agriculture','farmer','farming','crop','kisan'],
                'health': ['health','medical','hospital','doctor','medicine','ayushman'],
                'education': ['education','school','college','student','scholarship'],
                'employment': ['employment','job','work','skill','training']
            }
            for s, kws in sectors.items():
                if any(k in ql for k in kws):
                    return {'intent': 'sector_query', 'sector': s, 'scheme_name': ''}
            # Application date fallback
            if re.search(r'(last\s*date|deadline|closing\s*date|apply\s*by)', ql):
                return {'intent': 'application_date_query', 'sector': '', 'scheme_name': ''}
            # Greeting fallback covered elsewhere
            return {'intent': 'unknown', 'sector': '', 'scheme_name': ''}
        except Exception:
            return None

    def _detect_scheme_name_from_text(self, text: str) -> Optional[str]:
        try:
            from django.db.models import Q
            q = (text or '').strip()
            if not q:
                return None
            # Try full text contains first
            obj = GovernmentScheme.objects.filter(title__icontains=q).order_by('id').first()
            if obj:
                return obj.title
            # Try extracting within parentheses as alias
            import re as _re
            m = _re.search(r"\(([^)]+)\)", q)
            if m:
                alias = m.group(1).strip()
                obj = GovernmentScheme.objects.filter(Q(title__iexact=alias) | Q(title__icontains=alias)).order_by('id').first()
                if obj:
                    return obj.title
            # Try splitting words and matching longer n-grams
            words = [w for w in re.findall(r"[\w-]+", q, flags=re.I) if len(w) > 2]
            for n in range(min(5, len(words)), 1, -1):
                for i in range(0, len(words)-n+1):
                    phrase = " ".join(words[i:i+n])
                    obj = GovernmentScheme.objects.filter(title__icontains=phrase).order_by('id').first()
                    if obj:
                        return obj.title
            return None
        except Exception:
            return None

    def _classify_greeting(self, query: str) -> Optional[bool]:
        try:
            q = (query or '').strip()
            if not q:
                return None
            # Fast local regex check first (covers common typos and multilingual forms)
            ql = q.lower()
            patterns = [
                r'\bhi+\b', r'\bhello+\b', r'\bhey+\b', r'\bheya?\b', r'\bhye+\b', r'\bhelo+\b', r'\bhiya\b',
                r'\bhow\s+are\s+you\b',
                r'\bgood\s*(morning|afternoon|evening)\b', r'\bnamaste\b', r'\bnamaskar\b',
                r'ನಮಸ್ಕಾರ', r'ಹಲೋ'
            ]
            for p in patterns:
                if re.search(p, ql):
                    return True
            holder = {'res': None}
            def _job():
                try:
                    holder['res'] = gemini_is_greeting(q)
                except Exception:
                    holder['res'] = None
            t = threading.Thread(target=_job, daemon=True)
            t.start()
            try:
                timeout = float(os.environ.get('GREETING_CLASSIFY_TIMEOUT', '1.0'))
            except Exception:
                timeout = 1.0
            t.join(timeout=timeout)
            if t.is_alive():
                pass
            res = holder['res']
            if res is not None:
                return res
            return False
        except Exception:
            return None
    
    def _extract_keywords(self, query: str) -> List[str]:
        """Extract keywords from the query"""
        # Remove common stop words
        stop_words = {
            'i', 'me', 'my', 'myself', 'we', 'our', 'ours', 'ourselves', 'you', 'your', 'yours',
            'yourself', 'yourselves', 'he', 'him', 'his', 'himself', 'she', 'her', 'hers',
            'herself', 'it', 'its', 'itself', 'they', 'them', 'their', 'theirs', 'themselves',
            'what', 'which', 'who', 'whom', 'this', 'that', 'these', 'those', 'am', 'is', 'are',
            'was', 'were', 'be', 'been', 'being', 'have', 'has', 'had', 'having', 'do', 'does',
            'did', 'doing', 'a', 'an', 'the', 'and', 'but', 'if', 'or', 'because', 'as', 'until',
            'while', 'of', 'at', 'by', 'for', 'with', 'through', 'during', 'before', 'after',
            'above', 'below', 'up', 'down', 'in', 'out', 'on', 'off', 'over', 'under', 'again',
            'further', 'then', 'once', 'here', 'there', 'when', 'where', 'why', 'how', 'all',
            'any', 'both', 'each', 'few', 'more', 'most', 'other', 'some', 'such', 'no', 'nor',
            'not', 'only', 'own', 'same', 'so', 'than', 'too', 'very', 'can', 'will', 'just',
            'should', 'now', 'please', 'thank', 'thanks'
        }
        
        # Extract words
        words = re.findall(r'\b\w+\b', query.lower())
        keywords = [word for word in words if word not in stop_words and len(word) > 2]
        
        return keywords[:10]  # Limit to 10 keywords
    
    def _extract_entities(self, query: str) -> Dict:
        """Extract entities from the query"""
        entities = {
            'sectors': [],
            'age_groups': [],
            'genders': [],
            'locations': [],
            'scheme_types': []
        }
        
        query_lower = query.lower()
        
        # Extract sectors
        sector_keywords = {
            'agriculture': ['agriculture', 'farmer', 'farming', 'crop', 'irrigation', 'kisan'],
            'health': ['health', 'medical', 'hospital', 'doctor', 'medicine', 'treatment'],
            'education': ['education', 'school', 'college', 'student', 'scholarship', 'learning'],
            'employment': ['employment', 'job', 'work', 'skill', 'training', 'rogar'],
            'social_welfare': ['welfare', 'pension', 'widow', 'disabled', 'senior', 'social'],
            'women_empowerment': ['women', 'girl', 'female', 'empowerment', 'beti', 'mahila'],
            'youth_development': ['youth', 'young', 'student', 'youth development']
        }
        
        for sector, keywords in sector_keywords.items():
            if any(keyword in query_lower for keyword in keywords):
                entities['sectors'].append(sector)
        
        # Extract age groups
        age_patterns = {
            'children': ['child', 'children', 'kid', 'kids', 'minor', 'under 18'],
            'youth': ['youth', 'young', 'teenager', '18-30', '18-35'],
            'adult': ['adult', 'middle age', '30-60', '35-60'],
            'senior': ['senior', 'elderly', 'old', 'above 60', '60+', 'pension']
        }
        
        for age_group, patterns in age_patterns.items():
            if any(pattern in query_lower for pattern in patterns):
                entities['age_groups'].append(age_group)
        
        # Extract genders
        if any(word in query_lower for word in ['women', 'woman', 'girl', 'female', 'ladies']):
            entities['genders'].append('female')
        if any(word in query_lower for word in ['men', 'man', 'boy', 'male', 'gentlemen']):
            entities['genders'].append('male')
        
        return entities
    
    def _search_schemes(self, query: str, keywords: List[str], entities: Dict, intent: str) -> List[Dict]:
        """Search for relevant schemes using PostgreSQL (Django ORM) and MongoDB, then merge results"""
        results: List[Dict] = []

        # --- 1) PostgreSQL search (Django ORM) ---
        try:
            qs = GovernmentScheme.objects.select_related('sector').all()

            # Sector filter from entities (expects sector names like 'agriculture')
            if entities.get('sectors'):
                # Match by Sector.name (iexact or icontains) for robustness
                from django.db.models import Q
                sector_q = Q()
                for s in entities['sectors']:
                    term = (s or '').replace('_', ' ').strip()
                    if term:
                        sector_q |= (
                            Q(sector__name__iexact=term) |
                            Q(sector__name__iexact=s) |
                            Q(sector__name__icontains=term)
                        )
                if sector_q:
                    qs = qs.filter(sector_q)

            # Keyword filters on title/description/department
            if keywords:
                from django.db.models import Q
                kw_q = Q()
                for kw in keywords[:10]:
                    kw_q |= Q(title__icontains=kw) | Q(description__icontains=kw) | Q(department__icontains=kw)
                qs = qs.filter(kw_q)

            # Basic text query fallback if no keywords
            if not keywords and query:
                from django.db.models import Q
                qs = qs.filter(Q(title__icontains=query) | Q(description__icontains=query))

            qs = qs.order_by('-id')[:25]

            # Map ORM objects to dicts used downstream
            for obj in qs:
                try:
                    results.append({
                        '_id': f'pg:{obj.id}',
                        'title': obj.title or '',
                        'description': (obj.description or ''),
                        'short_description': (obj.description or ''),
                        'sector': (obj.sector.name if getattr(obj, 'sector', None) else ''),
                        'ministry': '',
                        'department': obj.department or '',
                        'government_level': '',
                        'state': '',
                        'eligibility_criteria': obj.eligibility_criteria or '',
                        'benefits': obj.benefits or '',
                        'application_process': '',
                        'application_link': obj.application_link or '',
                        'launch_date': str(obj.launch_date) if obj.launch_date else '',
                        'last_date': str(obj.last_date) if obj.last_date else '',
                        'helpline_number': '',
                        'email': '',
                        'website': '',
                        'source_url': obj.application_link or '',
                        'keywords': [],
                        'search_tags': [],
                        'language': 'en',
                        'is_active': True,
                    })
                except Exception:
                    continue
        except Exception as e:
            logger.error(f"PostgreSQL search failed: {e}")

        # --- 2) MongoDB search (run with timeout to avoid hangs) ---
        mongo_results: List[Dict] = []
        try:
            import threading, sys, os
            sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            from mongodb_adapter import MongoDBAdapter

            def _mongo_job(out_list: List[Dict]):
                try:
                    adapter = MongoDBAdapter()
                    res = adapter.search_schemes(query, keywords, entities, intent)
                    if res:
                        out_list.extend(res)
                except Exception as ex:
                    logger.error(f"MongoDB search failed inside thread: {ex}")

            holder: List[Dict] = []
            t = threading.Thread(target=_mongo_job, args=(holder,), daemon=True)
            t.start()
            mongo_timeout = 0.8
            try:
                mongo_timeout = float(os.environ.get('MONGO_SEARCH_TIMEOUT', mongo_timeout))
            except Exception:
                mongo_timeout = 0.8
            t.join(timeout=mongo_timeout)
            if t.is_alive():
                logger.warning(f"MongoDB search timed out (>{mongo_timeout}s); continuing with PostgreSQL results only")
            else:
                mongo_results = holder
        except Exception as e:
            logger.error(f"MongoDB search setup failed: {e}")
            mongo_results = []

        # If sector filtering produced no rows but we have sector terms, try a light text fallback
        if not results and entities.get('sectors'):
            try:
                from django.db.models import Q
                text_q = Q()
                for s in entities['sectors']:
                    term = (s or '').replace('_', ' ').strip()
                    if term:
                        text_q |= Q(title__icontains=term) | Q(description__icontains=term) | Q(department__icontains=term)
                if text_q:
                    for obj in GovernmentScheme.objects.filter(text_q).order_by('-id')[:15]:
                        try:
                            results.append({
                                '_id': f'pg:{obj.id}',
                                'title': obj.title or '',
                                'description': (obj.description or ''),
                                'short_description': (obj.description or ''),
                                'sector': (obj.sector.name if getattr(obj, 'sector', None) else ''),
                                'ministry': '',
                                'department': obj.department or '',
                                'government_level': '',
                                'state': '',
                                'eligibility_criteria': obj.eligibility_criteria or '',
                                'benefits': obj.benefits or '',
                                'application_process': '',
                                'application_link': obj.application_link or '',
                                'launch_date': str(obj.launch_date) if obj.launch_date else '',
                                'last_date': str(obj.last_date) if obj.last_date else '',
                                'helpline_number': '',
                                'email': '',
                                'website': '',
                                'source_url': obj.application_link or '',
                                'keywords': [],
                                'search_tags': [],
                                'language': 'en',
                                'is_active': True,
                            })
                        except Exception:
                            continue
            except Exception:
                pass

        # --- 3) Merge and de-duplicate (by title + application/source link) ---
        seen = set()
        merged: List[Dict] = []
        def make_key(item: Dict) -> str:
            title = (item.get('title') or '').strip().lower()
            link = (item.get('application_link') or item.get('source_url') or '').strip().lower()
            return f"{title}|{link}"

        for item in results + mongo_results:
            key = make_key(item)
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)

        return merged[:50]
    
    def _generate_response(self, query: str, schemes: List[Dict], intent: str, language: str) -> Dict:
        """Generate response based on query and found schemes"""
        try:
            if not schemes:
                return {
                    'text': self._get_no_results_response(intent, language),
                    'confidence': 0.5,
                    'intent': intent,
                    'scheme_count': 0
                }
            
            # Generate response based on intent
            if intent == 'greeting':
                response_text = self._get_greeting_response(language)
            elif intent == 'help':
                response_text = self._get_help_response(language)
            elif intent == 'get_info':
                response_text = self._get_info_response(schemes, language)
            elif intent == 'eligibility':
                response_text = self._get_eligibility_response(schemes, language)
            elif intent == 'application':
                response_text = self._get_application_response(schemes, language)
            elif intent == 'benefits':
                response_text = self._get_benefits_response(schemes, language)
            else:
                response_text = self._get_general_response(schemes, query, language)
            
            # Try Gemini enhancement for friendlier, more detailed output grounded in DB results
            try:
                enhanced_holder = {'text': None}
                def _enhance():
                    try:
                        enhanced_holder['text'] = gemini_enhance_response(query, language, response_text, schemes, intent)
                    except Exception:
                        enhanced_holder['text'] = None
                t = threading.Thread(target=_enhance, daemon=True)
                t.start()
                t.join(timeout=float(os.environ.get('GEMINI_ENHANCE_TIMEOUT', '1.5')))
                if not t.is_alive() and enhanced_holder['text']:
                    response_text = enhanced_holder['text']
            except Exception:
                pass
            
            return {
                'text': response_text,
                'confidence': 0.8,
                'intent': intent,
                'scheme_count': len(schemes)
            }
            
        except Exception as e:
            logger.error(f"Error generating response: {e}")
            return {
                'text': self._get_error_response(language),
                'confidence': 0.0,
                'intent': intent,
                'scheme_count': 0
            }
    
    def _get_greeting_response(self, language: str) -> str:
        """Get greeting response"""
        responses = {
            'en': "Hello! I'm your Government Scheme Assistant. I can help you find information about various government schemes. What would you like to know?",
            'hi': "नमस्ते! मैं आपका सरकारी योजना सहायक हूं। मैं आपको विभिन्न सरकारी योजनाओं के बारे में जानकारी देने में मदद कर सकता हूं। आप क्या जानना चाहते हैं?",
            'kn': "ನಮಸ್ಕಾರ! ನಾನು ನಿಮ್ಮ ಸರ್ಕಾರಿ ಯೋಜನೆ ಸಹಾಯಕ. ನಾನು ವಿವಿಧ ಸರ್ಕಾರಿ ಯೋಜನೆಗಳ ಬಗ್ಗೆ ಮಾಹಿತಿ ನೀಡಲು ನಿಮಗೆ ಸಹಾಯ ಮಾಡಬಹುದು. ನೀವು ಏನು ತಿಳಿಯಲು ಬಯಸುತ್ತೀರಿ?"
        }
        return responses.get(language, responses['en'])
    
    def _get_help_response(self, language: str) -> str:
        """Get help response"""
        responses = {
            'en': "I can help you with:\n• Finding government schemes by sector (agriculture, health, education, employment)\n• Checking eligibility criteria\n• Understanding benefits and application process\n• Getting scheme details and contact information\n\nJust ask me about any scheme or topic!",
            'hi': "मैं आपकी इन चीजों में मदद कर सकता हूं:\n• क्षेत्र के अनुसार सरकारी योजनाएं खोजना (कृषि, स्वास्थ्य, शिक्षा, रोजगार)\n• पात्रता मानदंड जांचना\n• लाभ और आवेदन प्रक्रिया समझना\n• योजना विवरण और संपर्क जानकारी प्राप्त करना\n\nबस किसी भी योजना या विषय के बारे में पूछें!",
            'kn': "ನಾನು ನಿಮಗೆ ಇವುಗಳಲ್ಲಿ ಸಹಾಯ ಮಾಡಬಹುದು:\n• ಕ್ಷೇತ್ರದ ಪ್ರಕಾರ ಸರ್ಕಾರಿ ಯೋಜನೆಗಳನ್ನು ಹುಡುಕುವುದು (ಕೃಷಿ, ಆರೋಗ್ಯ, ಶಿಕ್ಷಣ, ಉದ್ಯೋಗ)\n• ಅರ್ಹತಾ ಮಾನದಂಡಗಳನ್ನು ಪರಿಶೀಲಿಸುವುದು\n• ಪ್ರಯೋಜನಗಳು ಮತ್ತು ಅರ್ಜಿ ಪ್ರಕ್ರಿಯೆಯನ್ನು ಅರ್ಥಮಾಡಿಕೊಳ್ಳುವುದು\n• ಯೋಜನೆ ವಿವರಗಳು ಮತ್ತು ಸಂಪರ್ಕ ಮಾಹಿತಿ ಪಡೆಯುವುದು\n\nಯಾವುದೇ ಯೋಜನೆ ಅಥವಾ ವಿಷಯದ ಬಗ್ಗೆ ಕೇಳಿ!"
        }
        return responses.get(language, responses['en'])
    
    def _get_info_response(self, schemes: List[Dict], language: str) -> str:
        """Get information response"""
        if not schemes:
            return self._get_no_results_response('get_info', language)
        
        scheme = schemes[0]
        response = f"Here's information about {scheme['title']}:\n\n"
        response += f"Description: {scheme['short_description']}\n\n"
        
        if scheme.get('ministry'):
            response += f"Ministry: {scheme['ministry']}\n"
        if scheme.get('department'):
            response += f"Department: {scheme['department']}\n"
        if scheme.get('eligibility_criteria'):
            response += f"Eligibility: {scheme['eligibility_criteria']}\n"
        
        response += f"\nFor more details, visit: {scheme.get('source_url', 'N/A')}"
        
        return response
    
    def _get_eligibility_response(self, schemes: List[Dict], language: str) -> str:
        """Get eligibility response"""
        if not schemes:
            return self._get_no_results_response('eligibility', language)
        
        response = "Here are the eligibility criteria for relevant schemes:\n\n"
        
        for i, scheme in enumerate(schemes[:3], 1):
            response += f"{i}. {scheme['title']}\n"
            if scheme.get('eligibility_criteria'):
                response += f"   Eligibility: {scheme['eligibility_criteria']}\n\n"
        
        return response
    
    def _get_application_response(self, schemes: List[Dict], language: str) -> str:
        """Get application process response"""
        if not schemes:
            return self._get_no_results_response('application', language)
        
        response = "Here's how to apply for relevant schemes:\n\n"
        
        for i, scheme in enumerate(schemes[:3], 1):
            response += f"{i}. {scheme['title']}\n"
            if scheme.get('application_process'):
                response += f"   Process: {scheme['application_process']}\n"
            if scheme.get('application_link'):
                response += f"   Apply online: {scheme['application_link']}\n\n"
        
        return response
    
    def _get_benefits_response(self, schemes: List[Dict], language: str) -> str:
        """Get benefits response"""
        if not schemes:
            return self._get_no_results_response('benefits', language)
        
        response = "Here are the benefits of relevant schemes:\n\n"
        
        for i, scheme in enumerate(schemes[:3], 1):
            response += f"{i}. {scheme['title']}\n"
            if scheme.get('benefits'):
                response += f"   Benefits: {scheme['benefits']}\n\n"
        
        return response
    
    def _get_general_response(self, schemes: List[Dict], query: str, language: str) -> str:
        """Get general response"""
        if not schemes:
            return self._get_no_results_response('general_query', language)
        
        response = f"I found {len(schemes)} relevant scheme(s) for your query:\n\n"
        
        for i, scheme in enumerate(schemes[:5], 1):
            response += f"{i}. {scheme['title']}\n"
            response += f"   Sector: {scheme['sector'].title()}\n"
            response += f"   Description: {scheme['short_description']}\n"
            if scheme.get('ministry'):
                response += f"   Ministry: {scheme['ministry']}\n"
            response += f"   More info: {scheme.get('source_url', 'N/A')}\n\n"
        
        return response
    
    def _get_no_results_response(self, intent: str, language: str) -> str:
        """Get response when no schemes are found"""
        responses = {
            'en': "I couldn't find any schemes matching your query. Please try rephrasing your question or ask about a specific sector like agriculture, health, education, or employment.",
            'hi': "मुझे आपके प्रश्न से मेल खाने वाली कोई योजना नहीं मिली। कृपया अपना प्रश्न दोबारा पूछें या कृषि, स्वास्थ्य, शिक्षा या रोजगार जैसे किसी विशिष्ट क्षेत्र के बारे में पूछें।",
            'kn': "ನಿಮ್ಮ ಪ್ರಶ್ನೆಗೆ ಹೊಂದಾಣಿಕೆಯಾಗುವ ಯಾವುದೇ ಯೋಜನೆಗಳು ನನಗೆ ಸಿಗಲಿಲ್ಲ. ದಯವಿಟ್ಟು ನಿಮ್ಮ ಪ್ರಶ್ನೆಯನ್ನು ಮತ್ತೆ ಕೇಳಿ ಅಥವಾ ಕೃಷಿ, ಆರೋಗ್ಯ, ಶಿಕ್ಷಣ ಅಥವಾ ಉದ್ಯೋಗದಂತಹ ನಿರ್ದಿಷ್ಟ ಕ್ಷೇತ್ರದ ಬಗ್ಗೆ ಕೇಳಿ."
        }
        return responses.get(language, responses['en'])
    
    def _get_error_response(self, language: str) -> str:
        """Get error response"""
        responses = {
            'en': "I'm sorry, I encountered an error processing your request. Please try again or rephrase your question.",
            'hi': "मुझे खेद है, आपके अनुरोध को संसाधित करने में त्रुटि आई। कृपया पुनः प्रयास करें या अपना प्रश्न दोबारा पूछें।",
            'kn': "ಕ್ಷಮಿಸಿ, ನಿಮ್ಮ ವಿನಂತಿಯನ್ನು ಸಂಸ್ಕರಿಸುವಾಗ ದೋಷ ಸಂಭವಿಸಿದೆ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ ಅಥವಾ ನಿಮ್ಮ ಪ್ರಶ್ನೆಯನ್ನು ಮತ್ತೆ ಕೇಳಿ."
        }
        return responses.get(language, responses['en'])
    
    def _format_scheme(self, scheme: Dict) -> Dict:
        """Format scheme for API response"""
        return {
            'id': str(scheme.get('_id', '')),
            'title': scheme.get('title', ''),
            'description': scheme.get('description', ''),
            'short_description': scheme.get('short_description', ''),
            'sector': scheme.get('sector', ''),
            'ministry': scheme.get('ministry', ''),
            'department': scheme.get('department', ''),
            'government_level': scheme.get('government_level', ''),
            'state': scheme.get('state', ''),
            'eligibility_criteria': scheme.get('eligibility_criteria', ''),
            'benefits': scheme.get('benefits', ''),
            'application_process': scheme.get('application_process', ''),
            'application_link': scheme.get('application_link', ''),
            'launch_date': scheme.get('launch_date', ''),
            'last_date': scheme.get('last_date', ''),
            'helpline_number': scheme.get('helpline_number', ''),
            'email': scheme.get('email', ''),
            'website': scheme.get('website', ''),
            'source_url': scheme.get('source_url', ''),
            'keywords': scheme.get('keywords', []),
            'search_tags': scheme.get('search_tags', []),
            'language': scheme.get('language', 'en'),
            'is_active': scheme.get('is_active', True)
        }


# Global chatbot instance
chatbot = GovernmentChatbot()