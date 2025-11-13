"""
URL configuration for chatbot app
"""

from django.urls import path
from . import views

app_name = 'chatbot'

urlpatterns = [
    # Authentication
    path('login/', views.login_view, name='login'),
    path('register/', views.register_view, name='register'),
    path('logout/', views.logout_view, name='logout'),
    
    # Main page
    path('', views.index, name='index'),
    
    # Chat endpoints
    path('chat/text/', views.chat_text, name='chat_text'),
    path('chat/voice/', views.chat_voice, name='chat_voice'),
    path('chat/history/<str:session_id>/', views.get_chat_history, name='chat_history'),
    
    # Scheme search and details
    path('schemes/search/', views.search_schemes, name='search_schemes'),
    path('schemes/<str:scheme_id>/', views.get_scheme_details, name='scheme_details'),
    path('schemes/sectors/', views.get_sectors, name='get_sectors'),
    path('schemes/languages/', views.get_languages, name='get_languages'),
    
    # Admin helper endpoint used by admin change_form.html (choose non-admin prefix to avoid collision)
    path('chatbot-admin/generate-details/', views.admin_generate_details, name='admin_generate_details'),
    
    # Admin endpoints
    path('admin/schemes/', views.create_scheme, name='create_scheme'),
    path('admin/schemes/<str:scheme_id>/', views.update_scheme, name='update_scheme'),
    path('admin/schemes/<str:scheme_id>/delete/', views.delete_scheme, name='delete_scheme'),
    path('admin/scraping/run/', views.run_scraping, name='run_scraping'),
    
    # Utility endpoints
    path('health/', views.health_check, name='health_check'),
    
    # Test page
    path('mongodb_test.html', views.mongodb_test, name='mongodb_test'),
]