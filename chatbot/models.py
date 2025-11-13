# govt_voice_chatbot/chatbot/models.py
from django.db import models
from django.contrib.auth.models import User
import json

class Sector(models.Model):
    name = models.CharField(max_length=100, unique=True, help_text="Sector Name (e.g., Agriculture)")
    description = models.TextField(blank=True, null=True, help_text="Optional description for the sector")

    class Meta:
        db_table = 'sector'
        ordering = ['name'] # Optional: Order sectors alphabetically

    def __str__(self):
        return self.name

class GovernmentScheme(models.Model):
    """Model mapped to the PostgreSQL 'scheme' table."""
    title = models.CharField(max_length=255)
    department = models.CharField(max_length=255, blank=True, null=True)
    eligibility_criteria = models.TextField(db_column='eligibility', blank=True, null=True, help_text="Who can apply?")
    benefits = models.TextField(blank=True, null=True, help_text="What benefits are provided?")
    launch_date = models.DateField(db_column='start_date', blank=True, null=True, help_text="Scheme launch date")
    last_date = models.DateField(db_column='end_date', blank=True, null=True, help_text="Scheme end date (if any)")
    sector = models.ForeignKey(
        Sector,
        on_delete=models.CASCADE, # Deleting a sector deletes its schemes
        db_column='sector_id',
        related_name='schemes' # Helps in querying schemes from sector object
    )
    description = models.TextField(blank=True, null=True, help_text="Detailed description of the scheme")
    application_link = models.URLField(blank=True, null=True, help_text="Official link to apply or get info")
    required_documents = models.TextField(
        blank=True,
        null=True,
        help_text="List of documents required for application (e.g., one per line)"
    )
    origin = models.CharField(
        max_length=20,
        choices=[('manual', 'Manual'), ('scraped', 'Scraped')],
        default='manual',
        help_text="How this scheme entry was created"
    )

    # Define choices here for use in other models or admin filters
    LANGUAGE_CHOICES = [
         ('en', 'English'), ('hi', 'Hindi'), ('kn', 'Kannada'), ('ta', 'Tamil'),
         ('te', 'Telugu'), ('bn', 'Bengali'), ('gu', 'Gujarati'), ('mr', 'Marathi'),
         ('pa', 'Punjabi')
     ]


    class Meta:
        db_table = 'scheme'
        ordering = ['sector__name', 'title'] # Order by sector, then title
        indexes = [
            models.Index(fields=['department']),
            models.Index(fields=['sector']),
        ]

    def __str__(self):
        # Safely access sector name
        sector_name = self.sector.name if self.sector else "No Sector"
        return f"{self.title} ({sector_name})"

# --- Other models (ChatSession, ChatMessage, etc.) ---

class ChatSession(models.Model):
    """Model for storing chat sessions"""
    session_id = models.CharField(max_length=100, unique=True)
    user_ip = models.GenericIPAddressField(blank=True, null=True)
    LANGUAGE_CHOICES = [('en', 'English'), ('hi', 'Hindi'), ('kn', 'Kannada'), ('ta', 'Tamil'), ('te', 'Telugu'), ('bn', 'Bengali'), ('gu', 'Gujarati'), ('mr', 'Marathi'), ('pa', 'Punjabi')]
    language = models.CharField(max_length=10, choices=LANGUAGE_CHOICES, default='en')
    created_at = models.DateTimeField(auto_now_add=True)
    last_activity = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True)
    class Meta:
        db_table = 'chat_sessions'
    def __str__(self):
        return f"Session {self.session_id} - {self.language}"

class ChatMessage(models.Model):
    """Model for storing individual chat messages"""
    MESSAGE_TYPES = [('user', 'User'), ('bot', 'Bot'), ('system', 'System'), ('voice', 'Voice')]
    LANGUAGE_CHOICES = GovernmentScheme.LANGUAGE_CHOICES
    session = models.ForeignKey(ChatSession, on_delete=models.CASCADE)
    message_type = models.CharField(max_length=10, choices=MESSAGE_TYPES)
    text_content = models.TextField(help_text="Text content of the message")
    audio_file = models.FileField(upload_to='chat_audio/', blank=True, null=True)
    language = models.CharField(max_length=10, choices=LANGUAGE_CHOICES)
    timestamp = models.DateTimeField(auto_now_add=True)
    related_schemes = models.JSONField(default=list, help_text="IDs of schemes mentioned in this response")
    confidence_score = models.FloatField(blank=True, null=True, help_text="Confidence score for the response")
    class Meta:
        db_table = 'chat_messages'
        ordering = ['timestamp']
    def __str__(self):
        return f"{self.message_type}: {self.text_content[:50]}..."

# (Keep WebScrapingLog and AdminUser if you still have/need them)
class WebScrapingLog(models.Model):
    """Model for logging web scraping activities"""
    STATUS_CHOICES = [('success', 'Success'), ('failed', 'Failed'), ('partial', 'Partial'), ('started', 'Started')]
    source_url = models.URLField()
    source_name = models.CharField(max_length=200)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES)
    schemes_found = models.IntegerField(default=0)
    schemes_added = models.IntegerField(default=0)
    schemes_updated = models.IntegerField(default=0)
    error_message = models.TextField(blank=True, null=True)
    started_at = models.DateTimeField()
    completed_at = models.DateTimeField(blank=True, null=True)
    duration_seconds = models.IntegerField(blank=True, null=True)
    class Meta:
        db_table = 'scraping_logs'
        ordering = ['-started_at']
    def __str__(self):
        return f"{self.source_name} - {self.status} - {self.schemes_found} schemes"

class AdminUser(models.Model):
    """Extended user model for admin panel"""
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    role = models.CharField(max_length=20, choices=[('super_admin', 'Super Admin'), ('admin', 'Admin'), ('moderator', 'Moderator')], default='admin')
    can_scrape = models.BooleanField(default=True)
    can_manage_schemes = models.BooleanField(default=True)
    can_manage_users = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_login = models.DateTimeField(blank=True, null=True)
    class Meta:
        db_table = 'admin_users'
    def __str__(self):
        return f"{self.user.username} - {self.role}"

class ScrapedData(models.Model):
    """Unmanaged placeholder model to expose a custom Admin section for file-based scraped data."""
    class Meta:
        managed = False
        app_label = 'chatbot'
        verbose_name = 'Scraped Data'
        verbose_name_plural = 'Scraped Data'