import os
from typing import List, Dict
import pymongo


class MongoDBAdapter:
    def __init__(self):
        self.mongo_uri = os.getenv('MONGODB_URI', 'mongodb://localhost:27017/')
        self.database_name = os.getenv('MONGODB_DB', os.getenv('MONGODB_DATABASE', 'govt_schemes'))
        self.collection_name = os.getenv('MONGODB_COLLECTION', 'government_schemes')
        self._client = None
        self._collection = None
        self._connect()

    def _connect(self):
        self._client = pymongo.MongoClient(self.mongo_uri, serverSelectionTimeoutMS=5000)
        # Validate connection
        self._client.server_info()
        db = self._client[self.database_name]
        self._collection = db[self.collection_name]
        # Ensure helpful indexes for search speed (idempotent)
        try:
            self._collection.create_index([('title', 1)])
            self._collection.create_index([('sector', 1)])
            self._collection.create_index([('keywords', 1)])
            self._collection.create_index([('search_tags', 1)])
            # Optional text index for broader matches
            self._collection.create_index([('title', 'text'), ('description', 'text'), ('short_description', 'text')])
        except Exception:
            # Index creation best-effort; do not fail requests
            pass

    def search_schemes(self, query: str, keywords: List[str], entities: Dict, intent: str, limit: int = 10) -> List[Dict]:
        if self._collection is None:
            return []

        filters: Dict = {"is_active": True}

        # Sector mapping (entities -> stored values)
        sector_map = {
            'agriculture': 'Agriculture',
            'health': 'Health',
            'education': 'Education',
            'employment': 'Employment and Skill Development',
            'social_welfare': 'Social Welfare',
            'women_empowerment': 'Women and Child Development',
            'youth_development': 'Youth Development',
        }

        sectors = []
        for s in entities.get('sectors', []):
            mapped = sector_map.get(s)
            if mapped:
                sectors.append(mapped)
        if sectors:
            filters['sector'] = {"$in": sectors}

        or_clauses = []
        text = (query or '').strip()
        if text:
            regex = {"$regex": text, "$options": "i"}
            or_clauses.extend([
                {"title": regex},
                {"description": regex},
                {"short_description": regex},
                {"ministry": regex},
                {"department": regex},
                {"keywords": regex},
                {"search_tags": regex},
            ])

        for kw in (keywords or [])[:10]:
            if kw and len(kw) > 2:
                r = {"$regex": kw, "$options": "i"}
                or_clauses.extend([
                    {"title": r},
                    {"description": r},
                    {"short_description": r},
                    {"keywords": r},
                    {"search_tags": r},
                ])

        mongo_query: Dict = filters.copy()
        if or_clauses:
            mongo_query["$or"] = or_clauses

        results = list(self._collection.find(mongo_query).limit(int(limit) if limit else 10))
        if results:
            return results

        # Read-through cache: fallback to PostgreSQL via Django models
        try:
            from chatbot.models import GovernmentScheme
            from django.db.models import Q

            qs = GovernmentScheme.objects.all()

            # Sector filtering (map to Sector names)
            if sectors:
                qs = qs.filter(sector__name__in=sectors)

            # Build Q for query and keywords
            text_q = Q()
            if text:
                text_q |= Q(title__icontains=text)
                text_q |= Q(description__icontains=text)
                text_q |= Q(department__icontains=text)
                text_q |= Q(sector__name__icontains=text)
            for kw in (keywords or [])[:10]:
                if kw and len(kw) > 2:
                    text_q |= Q(title__icontains=kw) | Q(description__icontains=kw)
            if text_q:
                qs = qs.filter(text_q)

            qs = qs.select_related('sector')[: int(limit) if limit else 10]
            model_results = list(qs)
            if not model_results:
                return []

            # Transform and upsert into Mongo for future queries
            docs = [self._transform_model(m) for m in model_results]
            self._upsert_docs(docs)
            return docs
        except Exception:
            # If anything goes wrong with fallback, just return empty
            return []

    def _transform_model(self, m) -> Dict:
        sector_name = m.sector.name if getattr(m, 'sector_id', None) else ''
        return {
            '_id': f'sql:{m.pk}',
            'sql_id': m.pk,
            'title': m.title or '',
            'description': m.description or '',
            'short_description': (m.description or '')[:200],
            'sector': sector_name,
            'department': m.department or '',
            'eligibility_criteria': m.eligibility_criteria or '',
            'benefits': m.benefits or '',
            'application_process': '',
            'application_link': m.application_link or '',
            'launch_date': str(m.launch_date) if m.launch_date else '',
            'last_date': str(m.last_date) if m.last_date else '',
            'ministry': '',
            'government_level': '',
            'language': 'en',
            'keywords': [],
            'search_tags': [sector_name.lower()] if sector_name else [],
            'source_url': '',
            'is_active': True,
            'cached_at': __import__('datetime').datetime.utcnow(),
        }

    def _upsert_docs(self, docs: List[Dict]):
        try:
            for d in docs:
                self._collection.update_one({'_id': d['_id']}, {'$set': d}, upsert=True)
        except Exception:
            pass
