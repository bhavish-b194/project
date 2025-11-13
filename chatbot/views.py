"""
API views for the government voice chatbot
Handles text and voice queries, scheme search, and admin operations
"""

import json
import glob
import uuid
import logging
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django.utils.decorators import method_decorator
from django.views import View
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
from django.conf import settings
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status
from django.shortcuts import render, redirect
from django.views.decorators.csrf import csrf_exempt
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.contrib import messages
from .models import GovernmentScheme, ChatSession, ChatMessage
from .gemini_utils import generate_text_with_gemini
from .chatbot_logic import chatbot
from .voice_processing import voice_processor
from .web_scraper import scraper
import os
import tempfile
import requests
from bs4 import BeautifulSoup
import base64

logger = logging.getLogger(__name__)


def index(request):
    """
    Main page view
    """
    return render(request, 'chatbot/index.html')


def favicon(request):
    """Serve a tiny embedded favicon to avoid 404s on /favicon.ico."""
    # 16x16 transparent ICO, base64-encoded
    ico_b64 = (
        "AAABAAEAEBAAAAAAIABoAwAAFgAAACgAAAAQAAAAIAAAAAEABAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    )
    try:
        data = base64.b64decode(ico_b64)
        return HttpResponse(data, content_type='image/x-icon')
    except Exception:
        return HttpResponse(status=204)


@api_view(['POST'])
@permission_classes([AllowAny])
def chat_text(request):
    """
    Handle text-based chat queries
    """
    try:
        data = request.data
        query = data.get('query', '').strip()
        language = data.get('language', 'en')
        # Optional: choose online gTTS (True) or offline pyttsx3 (False)
        use_gtts = data.get('use_gtts', False)
        session_id = data.get('session_id')
        
        if not query:
            return Response({
                'success': False,
                'error': 'Query is required'
            }, status=status.HTTP_400_BAD_REQUEST)
        
        # Generate session ID if not provided
        if not session_id:
            session_id = str(uuid.uuid4())
        
        # Set chatbot session
        chatbot.set_session(session_id)
        
        # Process query
        result = chatbot.process_query(query, language)

        # Include TTS audio by default; client can disable with include_audio=false
        raw_flag = (request.data or {}).get('include_audio', True)
        if isinstance(raw_flag, bool):
            include_audio = raw_flag
        else:
            include_audio = str(raw_flag).strip().lower() not in ('false', '0', 'no', 'off', '')
        resp_text = ''
        try:
            resp_text = (result.get('response') or {}).get('text', '')
        except Exception:
            resp_text = ''
        audio_response = None
        if include_audio and resp_text:
            try:
                import threading
                holder = {'val': None}
                def _tts_job():
                    try:
                        holder['val'] = voice_processor.generate_voice_response(resp_text, language=language, use_gtts=use_gtts)
                    except Exception:
                        holder['val'] = None
                t = threading.Thread(target=_tts_job, daemon=True)
                t.start()
                t.join(timeout=6.0)
                if not t.is_alive():
                    audio_response = holder['val']
                else:
                    logger.warning('TTS generation timed out (>6s); returning response without audio')
            except Exception:
                audio_response = None
        if include_audio and audio_response is None and resp_text:
            logger.info('No audio_response generated for text response; check TTS logs above')
        
        payload = {
            'success': result['success'],
            'session_id': session_id,
            'response': result.get('response', {}),
            'schemes': result.get('schemes', []),
            'intent': result.get('intent', ''),
            'keywords': result.get('keywords', []),
            'language': result.get('language', language),
            'error': result.get('error')
        }
        if include_audio and audio_response:
            payload['audio_response'] = audio_response
        return Response(payload)
        
    except Exception as e:
        logger.error(f"Error in chat_text: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@csrf_exempt
@api_view(['POST'])
@permission_classes([AllowAny])  # Admin template posts with CSRF token
def admin_generate_details(request):
    """
    Generate scheme details (description, eligibility, benefits, documents)
    for the Django admin add/edit form using Gemini when available, with
    a deterministic local fallback.
    """
    try:
        data = request.data or {}
        title = (data.get('title') or '').strip()
        if not title:
            return Response({
                'success': False,
                'error': 'Title is required.'
            }, status=status.HTTP_400_BAD_REQUEST)

        # Build simple prompts for each field
        desc_prompt = f"Provide a concise 3-5 sentence description for the government scheme titled '{title}'."
        elig_prompt = f"List 3-6 bullet points of eligibility criteria for the government scheme titled '{title}'."
        ben_prompt = f"List 3-6 bullet points of key benefits for the government scheme titled '{title}'."
        doc_prompt = f"List 3-6 bullet points of required documents for the government scheme titled '{title}'."

        generated_description = generate_text_with_gemini(desc_prompt)
        generated_eligibility = generate_text_with_gemini(elig_prompt)
        generated_benefits = generate_text_with_gemini(ben_prompt)
        generated_documents = generate_text_with_gemini(doc_prompt)

        return Response({
            'success': True,
            'generated_description': generated_description,
            'generated_eligibility': generated_eligibility,
            'generated_benefits': generated_benefits,
            'generated_documents': generated_documents
        })

    except Exception as e:
        logger.error(f"Error in admin_generate_details: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

@api_view(['POST'])
@permission_classes([AllowAny])
def chat_voice(request):
    """
    Handle voice-based chat queries
    """
    try:
        # Get audio file from request
        audio_file = request.FILES.get('audio') or request.FILES.get('audio_file')
        language = request.data.get('language', 'en')
        # Optional: choose online gTTS (True) or offline pyttsx3 (False)
        use_gtts = request.data.get('use_gtts', False)
        session_id = request.data.get('session_id')
        
        if not audio_file:
            return Response({
                'success': False,
                'error': 'Audio file is required'
            }, status=status.HTTP_400_BAD_REQUEST)
        
        # Generate session ID if not provided
        if not session_id:
            session_id = str(uuid.uuid4())
        
        # Save uploaded file temporarily
        with tempfile.NamedTemporaryFile(delete=False, suffix='.wav') as temp_file:
            for chunk in audio_file.chunks():
                temp_file.write(chunk)
            temp_file_path = temp_file.name
        
        try:
            # Set chatbot session
            chatbot.set_session(session_id)
            
            # Process voice query - pass preferred_language to lock STT language when provided
            result = chatbot.process_voice_query(temp_file_path, use_gtts=use_gtts, preferred_language=language) 
            
            return Response({
                'success': result['success'],
                'session_id': session_id,
                'transcribed_text': result.get('transcribed_text', ''),
                'text_response': result.get('text_response', ''),
                'audio_response': result.get('audio_response', {}),
                'schemes': result.get('schemes', []),
                'language': result.get('language', language),
                'confidence': result.get('confidence', 0.0),
                'error': result.get('error')
            })
            
        finally:
            # Clean up temporary file
            if os.path.exists(temp_file_path):
                os.unlink(temp_file_path)
        
    except Exception as e:
        logger.error(f"Error in chat_voice: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@permission_classes([AllowAny])
def search_schemes(request):
    """
    Search schemes with filters
    """
    try:
        # Get query parameters
        query = request.GET.get('q', '')
        sector = request.GET.get('sector', '')
        language = request.GET.get('language', 'en')
        limit = int(request.GET.get('limit', 10))
        
        # Build filters
        filters = {'is_active': True}
        
        if sector:
            filters['sector'] = sector
        
        if language != 'en':
            filters['language'] = language
        
        # DB-based search
        from django.db.models import Q
        schemes = GovernmentScheme.objects.filter(**filters)
        if query:
            schemes = schemes.filter(Q(title__icontains=query) | Q(description__icontains=query))
        schemes = schemes[:limit]

        results = []
        for scheme in schemes:
            try:
                desc = scheme.description or ''
                link = scheme.application_link or ''
                if not desc and link:
                    try:
                        resp = requests.get(link, timeout=5)
                        if resp.ok:
                            soup = BeautifulSoup(resp.text, 'html.parser')
                            meta = soup.find('meta', attrs={'name': 'description'}) or soup.find('meta', attrs={'property': 'og:description'})
                            if meta and meta.get('content'):
                                desc = meta.get('content').strip()
                    except Exception:
                        pass
                results.append({
                    'id': str(scheme.id),
                    'title': scheme.title,
                    'description': desc,
                    'department': scheme.department or '',
                    'sector': (scheme.sector.name if getattr(scheme, 'sector', None) else ''),
                    'language': getattr(scheme, 'language', 'en'),
                    'application_link': link,
                    'source_url': getattr(scheme, 'source_url', '') or '',
                    'keywords': getattr(scheme, 'keywords', []),
                    'search_tags': getattr(scheme, 'search_tags', []),
                })
            except Exception:
                continue

        return Response({
            'success': True,
            'schemes': results,
            'total': len(results),
            'query': query,
            'filters': {
                'sector': sector,
                'language': language
            }
        })
        
    except Exception as e:
        logger.error(f"Error in search_schemes: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@permission_classes([AllowAny])
def get_scheme_details(request, scheme_id):
    """
    Get detailed information about a specific scheme
    """
    try:
        scheme = GovernmentScheme.objects.get(id=scheme_id, is_active=True)
        
        scheme_data = {
            'id': str(scheme.id),
            'title': scheme.title,
            'description': scheme.description,
            'short_description': scheme.short_description,
            'sector': scheme.sector,
            'sub_sectors': scheme.sub_sectors,
            'ministry': scheme.ministry,
            'department': scheme.department,
            'government_level': scheme.government_level,
            'state': scheme.state,
            'eligibility_criteria': scheme.eligibility_criteria,
            'benefits': scheme.benefits,
            'financial_assistance': scheme.financial_assistance,
            'application_process': scheme.application_process,
            'required_documents': scheme.required_documents,
            'application_link': scheme.application_link,
            'launch_date': scheme.launch_date.isoformat() if scheme.launch_date else None,
            'last_date': scheme.last_date.isoformat() if scheme.last_date else None,
            'validity_period': scheme.validity_period,
            'helpline_number': scheme.helpline_number,
            'email': scheme.email,
            'website': scheme.website,
            'source_url': scheme.source_url,
            'keywords': scheme.keywords,
            'search_tags': scheme.search_tags,
            'language': scheme.language,
            'title_translations': scheme.title_translations,
            'description_translations': scheme.description_translations,
            'is_active': scheme.is_active,
            'last_updated': scheme.last_updated.isoformat(),
            'created_at': scheme.created_at.isoformat()
        }
        
        return Response({
            'success': True,
            'scheme': scheme_data
        })
        
    except GovernmentScheme.DoesNotExist:
        return Response({
            'success': False,
            'error': 'Scheme not found'
        }, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        logger.error(f"Error in get_scheme_details: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@permission_classes([AllowAny])
def get_sectors(request):
    """
    Get list of available sectors
    """
    try:
        sectors = GovernmentScheme.objects.values_list('sector', flat=True).distinct()
        sector_choices = [choice[0] for choice in GovernmentScheme.SECTOR_CHOICES]
        
        return Response({
            'success': True,
            'sectors': list(sectors),
            'available_sectors': sector_choices
        })
        
    except Exception as e:
        logger.error(f"Error in get_sectors: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@permission_classes([AllowAny])
def get_languages(request):
    """
    Get list of supported languages
    """
    try:
        language_choices = [choice[0] for choice in GovernmentScheme.LANGUAGE_CHOICES]
        
        return Response({
            'success': True,
            'languages': language_choices
        })
        
    except Exception as e:
        logger.error(f"Error in get_languages: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['POST'])
@permission_classes([AllowAny])
def run_scraping(request):
    """
    Run web scraping to update schemes database
    """
    try:
        # Run scraping
        result = scraper.run_full_scraping()
        
        return Response({
            'success': True,
            'message': 'Scraping completed successfully',
            'result': result
        })
        
    except Exception as e:
        logger.error(f"Error in run_scraping: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@permission_classes([AllowAny])
def get_chat_history(request, session_id):
    """
    Get chat history for a session
    """
    try:
        session = ChatSession.objects.get(session_id=session_id)
        messages = ChatMessage.objects.filter(session=session).order_by('timestamp')
        
        message_data = []
        for message in messages:
            message_data.append({
                'id': str(message.id),
                'message_type': message.message_type,
                'text_content': message.text_content,
                'language': message.language,
                'timestamp': message.timestamp.isoformat(),
                'related_schemes': [str(scheme_id) for scheme_id in message.related_schemes],
                'confidence_score': message.confidence_score
            })
        
        return Response({
            'success': True,
            'session_id': session_id,
            'messages': message_data,
            'total_messages': len(message_data)
        })
        
    except ChatSession.DoesNotExist:
        return Response({
            'success': False,
            'error': 'Session not found'
        }, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        logger.error(f"Error in get_chat_history: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@permission_classes([AllowAny])
def mongodb_test(request):
    """
    MongoDB test page view
    """
    return render(request, 'chatbot/mongodb_test.html')


def health_check(request):
    """
    Health check endpoint
    """
    try:
        # Check database connection
        scheme_count = GovernmentScheme.objects.count()
        
        return Response({
            'success': True,
            'status': 'healthy',
            'database_connected': True,
            'total_schemes': scheme_count,
            'voice_processing_available': voice_processor.whisper_model is not None,
            'tts_available': voice_processor._get_tts_engine() is not None
        })
        
    except Exception as e:
        logger.error(f"Error in health_check: {e}")
        return Response({
            'success': False,
            'status': 'unhealthy',
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# Admin views
@api_view(['POST'])
@permission_classes([AllowAny])  # In production, add proper authentication
def create_scheme(request):
    """
    Create a new government scheme (Admin only)
    """
    try:
        data = request.data
        
        # Create scheme
        scheme = GovernmentScheme.objects.create(
            title=data.get('title'),
            description=data.get('description'),
            short_description=data.get('short_description', ''),
            sector=data.get('sector', 'other'),
            sub_sectors=data.get('sub_sectors', []),
            ministry=data.get('ministry', ''),
            department=data.get('department', ''),
            government_level=data.get('government_level', 'central'),
            state=data.get('state'),
            eligibility_criteria=data.get('eligibility_criteria', ''),
            benefits=data.get('benefits', ''),
            financial_assistance=data.get('financial_assistance'),
            application_process=data.get('application_process', ''),
            required_documents=data.get('required_documents', []),
            application_link=data.get('application_link'),
            launch_date=data.get('launch_date'),
            last_date=data.get('last_date'),
            validity_period=data.get('validity_period'),
            helpline_number=data.get('helpline_number'),
            email=data.get('email'),
            website=data.get('website'),
            source_url=data.get('source_url', ''),
            language=data.get('language', 'en'),
            title_translations=data.get('title_translations', {}),
            description_translations=data.get('description_translations', {}),
            keywords=data.get('keywords', []),
            search_tags=data.get('search_tags', []),
            is_active=data.get('is_active', True)
        )
        
        return Response({
            'success': True,
            'message': 'Scheme created successfully',
            'scheme_id': str(scheme.id)
        })
        
    except Exception as e:
        logger.error(f"Error in create_scheme: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['PUT'])
@permission_classes([AllowAny])  # In production, add proper authentication
def update_scheme(request, scheme_id):
    """
    Update an existing government scheme (Admin only)
    """
    try:
        scheme = GovernmentScheme.objects.get(id=scheme_id)
        data = request.data
        
        # Update fields
        for field, value in data.items():
            if hasattr(scheme, field):
                setattr(scheme, field, value)
        
        scheme.save()
        
        return Response({
            'success': True,
            'message': 'Scheme updated successfully',
            'scheme_id': str(scheme.id)
        })
        
    except GovernmentScheme.DoesNotExist:
        return Response({
            'success': False,
            'error': 'Scheme not found'
        }, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        logger.error(f"Error in update_scheme: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['DELETE'])
@permission_classes([AllowAny])  # In production, add proper authentication
def delete_scheme(request, scheme_id):
    """
    Delete a government scheme (Admin only)
    """
    try:
        scheme = GovernmentScheme.objects.get(id=scheme_id)
        scheme.delete()
        
        return Response({
            'success': True,
            'message': 'Scheme deleted successfully'
        })
        
    except GovernmentScheme.DoesNotExist:
        return Response({
            'success': False,
            'error': 'Scheme not found'
        }, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        logger.error(f"Error in delete_scheme: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# Authentication views
def login_view(request):
    """
    User login view
    """
    if request.user.is_authenticated:
        return redirect('chatbot:index')
    
    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        next_url = request.POST.get('next', '/')
        
        user = authenticate(request, username=username, password=password)
        
        if user is not None:
            auth_login(request, user)
            messages.success(request, f'Welcome back, {user.username}!')
            return redirect(next_url)
        else:
            messages.error(request, 'Invalid username or password.')
    
    return render(request, 'chatbot/login.html')


def register_view(request):
    """
    User registration view
    """
    if request.user.is_authenticated:
        return redirect('chatbot:index')
    
    if request.method == 'POST':
        username = request.POST.get('username')
        email = request.POST.get('email')
        password1 = request.POST.get('password1')
        password2 = request.POST.get('password2')
        
        # Validation
        if password1 != password2:
            messages.error(request, 'Passwords do not match.')
            return render(request, 'chatbot/register.html')
        
        if User.objects.filter(username=username).exists():
            messages.error(request, 'Username already exists.')
            return render(request, 'chatbot/register.html')
        
        if User.objects.filter(email=email).exists():
            messages.error(request, 'Email already registered.')
            return render(request, 'chatbot/register.html')
        
        try:
            # Create user
            user = User.objects.create_user(
                username=username,
                email=email,
                password=password1
            )
            
            messages.success(request, 'Account created successfully! Please login.')
            return redirect('chatbot:login')
        
        except Exception as e:
            logger.error(f"Error creating user: {e}")
            messages.error(request, 'An error occurred during registration.')
    
    return render(request, 'chatbot/register.html')


def logout_view(request):
    """
    User logout view
    """
    auth_logout(request)
    messages.success(request, 'You have been logged out successfully.')
    return redirect('chatbot:login')