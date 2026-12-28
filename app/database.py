"""
app/database.py
─────────────────────────────────────────────────────────────────────
Firebase Firestore setup and client access.
"""

import logging
import json
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from typing import Generator
from app.config import settings

import firebase_admin
from firebase_admin import credentials, firestore

logger = logging.getLogger(__name__)

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

# ── Mock Firestore Client for Quota/Connectivity Fallback ───────────────────
class MockDocument:
    def __init__(self, id, data, collection_data=None, collection_name=""):
        self.id = id
        self._data = data
        self._collection_data = collection_data
        self.collection_name = collection_name
        self.exists = bool(data)

    def to_dict(self):
        return self._data
        
    @property
    def reference(self):
        return MockDocumentReference(self.id, self._collection_data, self.collection_name)
        
class MockDocumentReference:
    def __init__(self, id, collection_data, collection_name=""):
        self.id = id
        self._collection_data = collection_data
        self.collection_name = collection_name

    def get(self, *args, **kwargs):
        data = self._collection_data.get(self.id, {})
        return MockDocument(self.id, data, self._collection_data, self.collection_name)

    def set(self, data):
        self._collection_data[self.id] = data

    def update(self, data):
        if self.id not in self._collection_data:
            self._collection_data[self.id] = {}
        for key, value in data.items():
            self._collection_data[self.id][key] = value

    def delete(self):
        self._collection_data.pop(self.id, None)

class MockQuery:
    def __init__(self, collection_data, collection_name, source_data=None):
        self._data = collection_data
        self._source_data = source_data or collection_data
        self.collection_name = collection_name

    def where(self, filter=None) -> 'MockQuery':
        if not filter:
            return self
        field = filter.field_path
        op = filter.op_string
        val = filter.value
        filtered = {}
        for k, v in self._data.items():
            if op == "==" and v.get(field) == val:
                filtered[k] = v
            elif op == "<" and v.get(field) is not None and v.get(field) < val:
                filtered[k] = v
            elif op == "in" and v.get(field) in val:
                filtered[k] = v
        return MockQuery(filtered, self.collection_name, self._source_data)

    def order_by(self, field, direction=None) -> 'MockQuery':
        reverse = "DESCENDING" in str(direction)
        if field == "__name__":
            sorted_items = sorted(
                self._data.items(),
                key=lambda item: item[0],
                reverse=reverse,
            )
        else:
            sorted_items = sorted(
                self._data.items(),
                key=lambda item: (item[1].get(field) is None, item[1].get(field)),
                reverse=reverse,
            )
        return MockQuery(dict(sorted_items), self.collection_name, self._source_data)

    def select(self, field_paths) -> 'MockQuery':
        return MockQuery(self._data, self.collection_name, self._source_data)

    def start_after(self, doc_or_values) -> 'MockQuery':
        doc_id = getattr(doc_or_values, "id", doc_or_values)
        keys = list(self._data.keys())
        if doc_id in keys:
            idx = keys.index(doc_id)
            sliced = {k: self._data[k] for k in keys[idx + 1:]}
            return MockQuery(sliced, self.collection_name, self._source_data)
        return MockQuery(self._data, self.collection_name, self._source_data)

    def limit(self, num) -> 'MockQuery':
        limited = {k: self._data[k] for k in list(self._data.keys())[:num]}
        return MockQuery(limited, self.collection_name, self._source_data)

    def stream(self):
        for k, v in self._data.items():
            yield MockDocument(k, v, self._source_data, self.collection_name)

    def get(self):
        return list(self.stream())

    def count(self) -> 'MockCountQuery':
        """Mimics Firestore aggregation .count().get()[0][0].value — costs 0 reads in mock."""
        data = self._data

        class MockCountQuery:
            def get(self):
                return [[SimpleNamespace(value=len(data))]]

        return MockCountQuery()

class MockCollection:
    def __init__(self, name, db_data):
        self.name = name
        self._db_data = db_data
        if name not in self._db_data:
            self._db_data[name] = {}

    def document(self, doc_id=None):
        if not doc_id:
            doc_id = str(uuid.uuid4())
        return MockDocumentReference(doc_id, self._db_data[self.name], self.name)

    def where(self, filter=None) -> MockQuery:
        return MockQuery(self._db_data[self.name], self.name).where(filter)

    def order_by(self, field, direction=None) -> MockQuery:
        return MockQuery(self._db_data[self.name], self.name).order_by(field, direction)

    def select(self, field_paths) -> MockQuery:
        return MockQuery(self._db_data[self.name], self.name).select(field_paths)

    def limit(self, num) -> MockQuery:
        return MockQuery(self._db_data[self.name], self.name).limit(num)

    def stream(self):
        return MockQuery(self._db_data[self.name], self.name).stream()
        
    def get(self):
        return MockQuery(self._db_data[self.name], self.name).get()

    def count(self):
        collection = self

        class CountQuery:
            def get(self):
                return [[SimpleNamespace(value=len(collection._db_data[collection.name]))]]

        return CountQuery()

class MockWriteBatch:
    def __init__(self):
        self._ops = []

    def set(self, ref, data):
        self._ops.append(("set", ref, data))

    def update(self, ref, data):
        self._ops.append(("update", ref, data))

    def delete(self, ref):
        self._ops.append(("delete", ref, None))

    def commit(self):
        for op, ref, data in self._ops:
            if op == "set":
                ref.set(data)
            elif op == "update":
                ref.update(data)
            elif op == "delete":
                ref.delete()
        self._ops.clear()


class MockFirestoreClient:
    def __init__(self):
        demo_uploaded_at = datetime.now(timezone.utc)
        self._data = {
            "news_sources": {
                "toi": {
                    "name": "Times of India",
                    "domain": "timesofindia.indiatimes.com",
                    "url": "https://timesofindia.indiatimes.com",
                    "feed_url": "https://timesofindia.indiatimes.com/rssfeedstopstories.cms"
                },
                "the_hindu": {
                    "name": "The Hindu",
                    "domain": "thehindu.com",
                    "url": "https://thehindu.com",
                    "feed_url": "https://thehindu.com/news/national/feeder/default.rss"
                },
                "udayavani": {
                    "name": "Udayavani",
                    "domain": "udayavani.com",
                    "url": "https://udayavani.com",
                    "feed_url": "https://www.udayavani.com/feed"
                },
                "suvarna": {
                    "name": "Suvarna News",
                    "domain": "kannada.asianetnews.com",
                    "url": "https://kannada.asianetnews.com",
                    "feed_url": "https://kannada.asianetnews.com/rss/news"
                }
            },
            "news_articles": {
                "art-1": {
                    "title_en": "India Leads Global Renewable Energy Expansion with New Tech Corridors",
                    "raw_title": "India Leads Global Renewable Energy Expansion with New Tech Corridors",
                    "summary": "The nation has surpassed targets for green energy adoption, launching massive infrastructure projects across several states to power the future.",
                    "content_en": "The nation has surpassed targets for green energy adoption, launching massive infrastructure projects across several states to power the future. These new technology corridors integrate smart-grid capabilities with traditional solar and wind harvesting, marking a significant milestone in India's climate commitments.",
                    "category": "Environment",
                    "tags": ["renewable", "energy", "tech", "climate"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuAmQNWeqwvCBaMweDiGU35PsVKslKpYaxBnFgURb7d22h-Zw83aFFbwd0hjBOuwL_oCov4xJjtvWsb40fjDf3hu_Gz3ckljh0vZ-JK5YI3ebgJ_iAvcd5alHh5dxkLTJvbPObDxLkmMOojGw3uPm0MaRkDcn03qS7Cf4BGUzCLSjHReJmqCr-uhjvCZIkbV4iGV97d2wzuy2mHHwLCkI6k6BRHJ_Vcf1TwGwKt1l0Jiky55gRu9EGq6RYc_38ceyyIznJxsafUOodQa",
                    "author": "PTI News Agency",
                    "is_breaking": True,
                    "source_id": "the_hindu",
                    "status": "published",
                    "priority": 1,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "renewable-energy-india",
                    "url_hash": "art-1-hash",
                    "original_url": "https://thehindu.com/renewable-energy-india"
                },
                "art-2": {
                    "title_en": "Bangalore's New Semiconductor Hub Set to Rival Global Tech Giants",
                    "raw_title": "Bangalore's New Semiconductor Hub Set to Rival Global Tech Giants",
                    "summary": "A billion-dollar investment in the outskirts of the Silicon Valley of India promises to revolutionize domestic chip manufacturing, reducing dependency on imports for the automotive and consumer electronics sectors.",
                    "content_en": "A billion-dollar investment in the outskirts of the Silicon Valley of India promises to revolutionize domestic chip manufacturing, reducing dependency on imports for the automotive and consumer electronics sectors.",
                    "category": "Technology",
                    "tags": ["semiconductor", "bangalore", "tech", "chips"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuBRuDzYsOCQPyaDdsJxp3bQGjDqXRbyFBCDwz3YSZWoTqh0Xf5fhJ4cAjbE61dC8l-mQ9azOFp9WNh3uqs_0B9voceo66EXxn1MuxHBfSshH-GsyHO59D2pL_LwiTy-0RWBuPvZ1YhbRjBi06L0TgX3cfFQf6qhhoS4hWG-LfvBSQbHiKoHZUVNfFIFf4XeCtyZhyhWugz7wuCluFx36ehCW5AJdcesvL1WuAE6Vicf12iuKk1iebQEd68iYZnLFLMZlM3qrWHnkGKN",
                    "author": "Samaya Times Bureau",
                    "is_breaking": False,
                    "source_id": "toi",
                    "status": "published",
                    "priority": 2,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "bangalore-semiconductor-hub",
                    "url_hash": "art-2-hash",
                    "original_url": "https://timesofindia.indiatimes.com/bangalore-semiconductor-hub"
                },
                "art-3": {
                    "title_en": "The Silent Resurgence of Hand-Woven Textiles in Digital Spaces",
                    "raw_title": "The Silent Resurgence of Hand-Woven Textiles in Digital Spaces",
                    "summary": "Traditional handloom weavers are finding new global markets through targeted e-commerce platforms, breathing new life into ancestral crafts.",
                    "content_en": "Traditional handloom weavers are finding new global markets through targeted e-commerce platforms, breathing new life into ancestral crafts. By utilizing social media and digital heritage platforms, local artisans are skipping middlemen and connecting directly with global buyers who value authenticity.",
                    "category": "Culture",
                    "tags": ["handloom", "textiles", "digital", "crafts"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuBbROVfAq0NipFP3e-tHRCKj1-_3hHxA-v-ZZEziVk7WiTSDSlMIb5GP3XwNTtXe9yG2dUf4iWiKTTzbOnYxmsSgN_2A-08ZB4N_eVBfHEnryomVw8erElMFHdt9XHwO2WDfEY4t_UXpMshlCpOEeat2H_Mdv2sXj4JOSdmxAAG_x8tJUOYQbEc8cKNQw2O5Je0VqVlmtFz-sRCgeB8aHPyQSQJ_7LfsrMw-eh0QYnOYnsAGY7wGTo1o1KYdu-QQNnoTQfIOtegpWwX",
                    "author": "Samaya Times Bureau",
                    "is_breaking": False,
                    "source_id": "toi",
                    "status": "published",
                    "priority": 3,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "hand-woven-textiles",
                    "url_hash": "art-3-hash",
                    "original_url": "https://timesofindia.indiatimes.com/hand-woven-textiles"
                },
                "art-4": {
                    "title_en": "The Silent Peaks: Climate Change and the Himalayan Echo",
                    "raw_title": "The Silent Peaks: Climate Change and the Himalayan Echo",
                    "summary": "Rising temperatures in the Himalayan region are altering glacial melt patterns, threatening water security for millions downstream.",
                    "content_en": "Rising temperatures in the Himalayan region are altering glacial melt patterns, threatening water security for millions downstream. Experts warn that immediate mitigation strategies are needed to protect fragile mountain ecosystems and downstream agriculture.",
                    "category": "Environment",
                    "tags": ["climate", "himalayas", "glacier", "water"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuDcbgVgG0kRNL_9eluUL6xEmU1SUaME9ZuQpUElRKkdIHKT4Qdii61JJ89Xwv5gPcQa2m-DSzzq8UHff7mY91mIhoxqsu222df-rQH3jpMT6OQx55V2x2yJytTyvJYM0YsaUSmMBhdveYidieJJ7e5TbyrSzooFUf2W4GMiuZRcIyGVeawLaxdf9Wg7Cb_Kip34E94YIU-fiCzU6ecgip3mr65EEjv0zLbEZF5rudonNddZuouiqcQwlF_4qroscer5F6-XA--1_H6i",
                    "author": "PTI News Agency",
                    "is_breaking": False,
                    "source_id": "the_hindu",
                    "status": "published",
                    "priority": 4,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "himalayan-climate-change",
                    "url_hash": "art-4-hash",
                    "original_url": "https://thehindu.com/himalayan-climate-change"
                },
                "art-5": {
                    "title_en": "Indian FinTech Ecosystem Reaches Historic Milestones in Global Transaction Share",
                    "raw_title": "Indian FinTech Ecosystem Reaches Historic Milestones in Global Transaction Share",
                    "summary": "Innovative local payment interfaces and new banking policies fuel massive adoption, setting new standards for digital transactions globally.",
                    "content_en": "Innovative local payment interfaces and new banking policies fuel massive adoption, setting new standards for digital transactions globally. Analysts predict continued double-digit growth as rural areas connect to digital corridors.",
                    "category": "Business",
                    "tags": ["fintech", "banking", "digital", "india"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuCaxE23c2d1QpMTzy_c4YTDFI1T5fdTb-yO3NLMPJK1BEN5znQSM2SVT0w4K_TPz5AZa94LTLDfV5Pi4kp-AAyeXfFgzABa-FHGp5wxjxYb7fV-YlIq2RYjjp9ytvt9aE2T77GT5uYWC4Aip543jfilukv8VtjGEsLqXiZYigMh23yV5PcyLBIOV0imso4-teRMCgANeLWUxSmUUz9sLrXdfYfCd62BJL73EveneklAr7ehUijuHQ-yqPZA1boRE7coDHpSvrN2qtgT",
                    "author": "Suvarna News Desk",
                    "is_breaking": False,
                    "source_id": "suvarna",
                    "status": "published",
                    "priority": 5,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "indian-fintech-milestone",
                    "url_hash": "art-5-hash",
                    "original_url": "https://kannada.asianetnews.com/indian-fintech-milestone"
                },
                "art-6": {
                    "title_en": "Championship Glory: India Clinches Historical Victory in Cricket Finals",
                    "raw_title": "Championship Glory: India Clinches Historical Victory in Cricket Finals",
                    "summary": "An extraordinary batting performance under high pressure seals the championship cup in a thrilling final match.",
                    "content_en": "An extraordinary batting performance under high pressure seals the championship cup in a thrilling final match. Millions celebrate the victory across the nation as players dedicate the win to the coaches and fans.",
                    "category": "Sports",
                    "tags": ["cricket", "championship", "victory", "sports"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuCk69fNzhAYhTrzm5pH4VuQy6tTJWFT5Zr0EErOmE4OeqMzJ6E8dI0C_ohynRiVxeJG_U_aq03x-8pPU29mXGkZhwyutwGLWBT4rzJEB0JuhS2Zv7HPqFcqK9-rdeC1xXlnsQ7BEAjE1hJqGxsdHkaY9-7Ebn2OS8cvssRRgMo4ol22yVQum42uOo0eBJrfBxS80n-auf8svMgDNglbKkJ-_WXkutI8OYNbXVBv7R0nASrn--1bvhLTKpHkmrQEsVs29uY8WhCbC-yg",
                    "author": "Udayavani Sports",
                    "is_breaking": True,
                    "source_id": "udayavani",
                    "status": "published",
                    "priority": 6,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "cricket-championship-victory",
                    "url_hash": "art-6-hash",
                    "original_url": "https://www.udayavani.com/cricket-championship-victory"
                },
                "art-7": {
                    "title_en": "Deep Space Telescope Uncovers Ancient Galaxies Near the Edge of the Observable Universe",
                    "raw_title": "Deep Space Telescope Uncovers Ancient Galaxies Near the Edge of the Observable Universe",
                    "summary": "Astrophysicists detect complex structures from the cosmic dawn, challenging existing cosmological theories on galaxy formation.",
                    "content_en": "Astrophysicists detect complex structures from the cosmic dawn, challenging existing cosmological theories on galaxy formation. This discovery opens new windows into dark matter distribution and early stellar chemical compositions.",
                    "category": "Technology",
                    "tags": ["space", "galaxy", "telescope", "astronomy"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuCvecB5lNEV1IWYV99mBJ-TjA7UVcDkBQ_4eAbTR1cQfwrL2W9eg3mhctoq1MyqHUfmiWSMND3UXyX5u8Hy2-VahRiKMnap01ilU2lB5PSmUO_P-gb4T-PEJTDQl_BncIQdXbsZAG7OIAxrquXLRTxPKZYKNbLNxKuVJiuTxCDIGD-CX6nfKlqRK_llcezCreRpU7oh4uwguXu1s2l1Ywl2FIGwlGX7ONkG4SWPM9vbCG-bVBd18JiG7EC9P1bI3V1W3d4VR1aGcaSP",
                    "author": "Science Daily Bureau",
                    "is_breaking": False,
                    "source_id": "the_hindu",
                    "status": "published",
                    "priority": 7,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "deep-space-telescope-galaxies",
                    "url_hash": "art-7-hash",
                    "original_url": "https://thehindu.com/deep-space-telescope-galaxies"
                },
                "art-8": {
                    "title_en": "Global Trade Routes Shift as Asian Maritime Logistics Hubs Expand Capacity",
                    "raw_title": "Global Trade Routes Shift as Asian Maritime Logistics Hubs Expand Capacity",
                    "summary": "Deepwater ports record historical cargo throughput, reducing supply-chain bottlenecks for manufacturing centers.",
                    "content_en": "Deepwater ports record historical cargo throughput, reducing supply-chain bottlenecks for manufacturing centers. Experts suggest new digital cargo auditing platforms have cut processing times by half.",
                    "category": "Business",
                    "tags": ["trade", "shipping", "logistics", "business"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuALmPbn_uSE3wHSsK-1fB2zdWuB2Rp25JGmG5xI18CKkUzUSEAcCLJppcrqbocliIy68SZ5RsZNd42AlFyjpV1koHbpUQ_-LESRCIUjZ5tMfa7kuRWXpFf0bEFwIZ2ExGSku9sgj0pW0TWBcJKMOSmwkGL6Mb0D1Gl9tMHFQ9EFsAwx1CCVwGxD4PmWlarf47TpEdnDj2avQyrqrP9iHKmbskdl1RBTDQcDj0kFbeuGrOewLp4xKivYoA6HQvG_EnbkqgLcgNNMNafY",
                    "author": "Samaya Times Bureau",
                    "is_breaking": False,
                    "source_id": "toi",
                    "status": "published",
                    "priority": 8,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "global-trade-logistics-hubs",
                    "url_hash": "art-8-hash",
                    "original_url": "https://timesofindia.indiatimes.com/global-trade-logistics-hubs"
                },
                "art-9": {
                    "title_en": "Global Leaders Convene for Landmark International Agreement on AI Safety Controls",
                    "raw_title": "Global Leaders Convene for Landmark International Agreement on AI Safety Controls",
                    "summary": "Dozens of nations sign a historic accord establishing common guardrails for frontier AI systems, ensuring safe and open development paradigms.",
                    "content_en": "Dozens of nations sign a historic accord establishing common guardrails for frontier AI systems, ensuring safe and open development paradigms. The agreement includes global verification frameworks and audit guidelines.",
                    "category": "World",
                    "tags": ["ai", "safety", "accord", "world"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuA28jQP7kF2uaR3TZmuEDyrs0Ses-ZHKtP-OpygPwe5N_S24Vu7lBNSDjZyhIxfrUE5priVo9N4gMfC6NcctWAwAFqyyrflIW5lGkUclbcsTo8wH3jnZ_WhL0d71h8Wh1fcJtb3JscXV29PADxv9H4km_XGcOUsf-3hJDkJSw4gDw6jrzuB66f3IxHrMAqpegVcZ8d0zKwTRgn1yMGlEMZ0NPgKBu8kD12orNf234o9gcwT3o4ZBrOxwYPtOqHaaXcqayt10IxxcVek",
                    "author": "Associated Press Bureau",
                    "is_breaking": True,
                    "source_id": "the_hindu",
                    "status": "published",
                    "priority": 9,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "global-ai-safety-accord",
                    "url_hash": "art-9-hash",
                    "original_url": "https://thehindu.com/global-ai-safety-accord"
                },
                "art-10": {
                    "title_en": "Medical Breakthrough: Gene-Editing Therapy Cures Rare Inherited Disease in Clinical Trials",
                    "raw_title": "Medical Breakthrough: Gene-Editing Therapy Cures Rare Inherited Disease in Clinical Trials",
                    "summary": "A target gene correction therapy successfully restores cellular function, marking a major milestone for molecular medicine.",
                    "content_en": "A target gene correction therapy successfully restores cellular function, marking a major milestone for molecular medicine. Researchers report no major adverse effects during the 12-month follow-up period.",
                    "category": "Technology",
                    "tags": ["medical", "gene", "therapy", "science"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuBuC27nXLMGt2FK3svxPWDJLH9lYyfoET9eJTGDZEDWhHrvBDNH5H2yMpcdPWHcJXHeJFEh1rgps2RQnVj7fUGXjOl-DwXBGKKTHRsB6TAyD2-ASUFMmGS6u5azWUGfCMYmGLJGz1QYCBm-nJ_khxKbAT1RSwH9bpNDtta5Q350S744mRlLWW_7ViT6idAPs6JWo9Dvqepp7aAVv-m6e0lFKZlv6AexV8y5AR8wvr_sEAYANfWuEv-DjBiQakEx7irmTu-mp4unSunr",
                    "author": "Health Science Reporter",
                    "is_breaking": False,
                    "source_id": "toi",
                    "status": "published",
                    "priority": 10,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "gene-editing-breakthrough",
                    "url_hash": "art-10-hash",
                    "original_url": "https://timesofindia.indiatimes.com/gene-editing-breakthrough"
                },
                "art-11": {
                    "title_en": "Preserving Heritage: Classical Carnatic Music Festivals Go Hybrid to Connect Global Listeners",
                    "raw_title": "Preserving Heritage: Classical Carnatic Music Festivals Go Hybrid to Connect Global Listeners",
                    "summary": "Historic classical music performances broadcast live from Chennai temples, bridging traditional audiences and the diaspora through digital arenas.",
                    "content_en": "Historic classical music performances broadcast live from Chennai temples, bridging traditional audiences and the diaspora through digital arenas. The new interactive broadcast features real-time translations of verses.",
                    "category": "Culture",
                    "tags": ["music", "festival", "heritage", "culture"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuCj0q4hmHOl1KtTGlxIqdo1jST5UJV2iLXHUjOe91k2IGSs-AaD4EKMT6rAe20yjaVlCKSFrJPxI6wlpuBc5qHNyLC1hdlpPwYX5Pp5xl9_uTuAmLw9QUij1X5m1XCg9Ssh7CQq47WjX8gKU2DX2bIGpRi8IFx61t0Q7hAWOtXYk3YLpwCS-9h5IoxIQXcNb1CLp9Tf0-ivyZN0zb5GNcnTTzWYELI_o2PGLROiLK_1NFSTHkmqpXKM9WH29_06WudsBx8eutDWdwjq",
                    "author": "Samaya Culture Desk",
                    "is_breaking": False,
                    "source_id": "toi",
                    "status": "published",
                    "priority": 11,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "carnatic-music-festival-hybrid",
                    "url_hash": "art-11-hash",
                    "original_url": "https://timesofindia.indiatimes.com/carnatic-music-festival-hybrid"
                },
                "art-12": {
                    "title_en": "Massive Afforestation Drives Transform Arid Zones in Western India",
                    "raw_title": "Massive Afforestation Drives Transform Arid Zones in Western India",
                    "summary": "Community-led agroforestry initiatives restore degraded soil patterns and create vital green corridors for native biodiversity.",
                    "content_en": "Community-led agroforestry initiatives restore degraded soil patterns and create vital green corridors for native biodiversity. Local water tables have risen significantly over the past three years of planting.",
                    "category": "Environment",
                    "tags": ["forest", "soils", "conservation", "environment"],
                    "image_url": "https://lh3.googleusercontent.com/aida-public/AB6AXuDRYo4tarHsrmPGKeLvKoSHiYNLWo30zMeZltw7NVaOOUaDCTZgt03MfpwTB2WU2Qn1KR83jyWLCs4VrFj5cyv7FEdmBKuju2jmrzozd4Anhs73WzCBPtPT1oVCHQImY1w8H8OWRK_-HGSJsu_gZ4qoGJWQUlnfEzUqH585Am_tl8iwlz1zdwwUT-sWWooyeZZG1usChC_6t25DFeEwQr-QktYznNDljUC8AU2QdBc9lQ2Orbh2QI7oT09lH2P2MW7KxD4iDylu4GA0",
                    "author": "PTI News Agency",
                    "is_breaking": False,
                    "source_id": "the_hindu",
                    "status": "published",
                    "priority": 12,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "afforestation-drives-arid-zones",
                    "url_hash": "art-12-hash",
                    "original_url": "https://thehindu.com/afforestation-drives-arid-zones"
                },
                "art-13": {
                    "title_en": "Quantum Computing Initiative Launched to Boost Defense and Cybersecurity",
                    "raw_title": "Quantum Computing Initiative Launched to Boost Defense and Cybersecurity",
                    "summary": "India launches its first national quantum lab, aiming to develop secure communications and cryptographic solutions.",
                    "content_en": "India launches its first national quantum lab, aiming to develop secure communications and cryptographic solutions. The initiative brings together defense scientists and academia.",
                    "category": "Technology",
                    "tags": ["quantum", "tech", "defense", "security"],
                    "image_url": "https://images.unsplash.com/photo-1635070041078-e363dbe005cb?w=600&auto=format&fit=crop&q=60",
                    "author": "Samaya News Service",
                    "is_breaking": True,
                    "source_id": "toi",
                    "status": "published",
                    "priority": 13,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "quantum-computing-initiative",
                    "url_hash": "art-13-hash",
                    "original_url": "https://timesofindia.indiatimes.com/quantum-computing-initiative"
                },
                "art-14": {
                    "title_en": "Indian Archery Team Sweeps Gold Medals at International Grand Prix",
                    "raw_title": "Indian Archery Team Sweeps Gold Medals at International Grand Prix",
                    "summary": "A flawless performance in both individual and team events secures India the top spot on the medal tally.",
                    "content_en": "A flawless performance in both individual and team events secures India the top spot on the medal tally. The archers credited their success to intense training camps.",
                    "category": "Sports",
                    "tags": ["archery", "sports", "gold", "grand-prix"],
                    "image_url": "https://images.unsplash.com/photo-1511193311914-0346f16efe90?w=600&auto=format&fit=crop&q=60",
                    "author": "Udayavani Sports",
                    "is_breaking": False,
                    "source_id": "udayavani",
                    "status": "published",
                    "priority": 14,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "indian-archery-gold-sweep",
                    "url_hash": "art-14-hash",
                    "original_url": "https://www.udayavani.com/indian-archery-gold-sweep"
                },
                "art-15": {
                    "title_en": "New Marine Sanctuary Declared off the Coast of Karnataka to Protect Coral Reefs",
                    "raw_title": "New Marine Sanctuary Declared off the Coast of Karnataka to Protect Coral Reefs",
                    "summary": "Environmentalists welcome the declaration, which bans commercial fishing and shipping in sensitive ecological zones.",
                    "content_en": "Environmentalists welcome the declaration, which bans commercial fishing and shipping in sensitive ecological zones. The sanctuary aims to protect local dolphin and sea turtle populations.",
                    "category": "Environment",
                    "tags": ["marine", "sanctuary", "coral", "karnataka"],
                    "image_url": "https://images.unsplash.com/photo-1546026423-cc4642628d2b?w=600&auto=format&fit=crop&q=60",
                    "author": "PTI News Agency",
                    "is_breaking": False,
                    "source_id": "the_hindu",
                    "status": "published",
                    "priority": 15,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "karnataka-marine-sanctuary",
                    "url_hash": "art-15-hash",
                    "original_url": "https://thehindu.com/karnataka-marine-sanctuary"
                },
                "art-16": {
                    "title_en": "E-Commerce Exports from Rural India Witness 40% Year-on-Year Growth",
                    "raw_title": "E-Commerce Exports from Rural India Witness 40% Year-on-Year Growth",
                    "summary": "Handicrafts and organic food items lead the surge as digital payment integration reaches remote districts.",
                    "content_en": "Handicrafts and organic food items lead the surge as digital payment integration reaches remote districts. The government has planned new logistics hubs to support rural micro-enterprises.",
                    "category": "Business",
                    "tags": ["business", "ecommerce", "rural", "exports"],
                    "image_url": "https://images.unsplash.com/photo-1454165804606-c3d57bc86b40?w=600&auto=format&fit=crop&q=60",
                    "author": "Suvarna News Desk",
                    "is_breaking": False,
                    "source_id": "suvarna",
                    "status": "published",
                    "priority": 16,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "rural-ecommerce-exports-growth",
                    "url_hash": "art-16-hash",
                    "original_url": "https://kannada.asianetnews.com/rural-ecommerce-exports-growth"
                },
                "art-17": {
                    "title_en": "Global Climate Summit Reaches Accord on Zero-Emission Maritime Shipping Lanes",
                    "raw_title": "Global Climate Summit Reaches Accord on Zero-Emission Maritime Shipping Lanes",
                    "summary": "Dozens of maritime nations pledge to establish green shipping corridors with zero-emission fuels by 2030.",
                    "content_en": "Dozens of maritime nations pledge to establish green shipping corridors with zero-emission fuels by 2030. This landmark decision marks a significant step forward for the shipping industry.",
                    "category": "World",
                    "tags": ["shipping", "climate", "accord", "green"],
                    "image_url": "https://images.unsplash.com/photo-1518241353330-0f7941c2d9b5?w=600&auto=format&fit=crop&q=60",
                    "author": "Associated Press Bureau",
                    "is_breaking": True,
                    "source_id": "the_hindu",
                    "status": "published",
                    "priority": 17,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "zero-emission-shipping-lanes",
                    "url_hash": "art-17-hash",
                    "original_url": "https://thehindu.com/zero-emission-shipping-lanes"
                },
                "art-18": {
                    "title_en": "Archaeologists Discover 2,000-Year-Old Artifacts in Southern India Dig Site",
                    "raw_title": "Archaeologists Discover 2,000-Year-Old Artifacts in Southern India Dig Site",
                    "summary": "Excavations reveal pottery, coins, and tools indicating ancient trade links with Mediterranean civilizations.",
                    "content_en": "Excavations reveal pottery, coins, and tools indicating ancient trade links with Mediterranean civilizations. Historians call this one of the most significant finds of the decade.",
                    "category": "Culture",
                    "tags": ["archaeology", "history", "culture", "india"],
                    "image_url": "https://images.unsplash.com/photo-1568605117036-5fe5e7bab0b7?w=600&auto=format&fit=crop&q=60",
                    "author": "Samaya Culture Desk",
                    "is_breaking": False,
                    "source_id": "toi",
                    "status": "published",
                    "priority": 18,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "ancient-artifacts-southern-india",
                    "url_hash": "art-18-hash",
                    "original_url": "https://timesofindia.indiatimes.com/ancient-artifacts-southern-india"
                },
                "art-19": {
                    "title_en": "India-Built AI Model Outperforms Commercial Systems in Medical Diagnosis",
                    "raw_title": "India-Built AI Model Outperforms Commercial Systems in Medical Diagnosis",
                    "summary": "Trained on diverse regional datasets, the open-source model assists radiologists in identifying early-stage lung anomalies.",
                    "content_en": "Trained on diverse regional datasets, the open-source model assists radiologists in identifying early-stage lung anomalies. Developers plan to roll it out to rural clinics next month.",
                    "category": "Technology",
                    "tags": ["ai", "medical", "healthcare", "tech"],
                    "image_url": "https://images.unsplash.com/photo-1576091160550-2173dba999ef?w=600&auto=format&fit=crop&q=60",
                    "author": "Samaya Times Bureau",
                    "is_breaking": False,
                    "source_id": "toi",
                    "status": "published",
                    "priority": 19,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "india-medical-ai-model",
                    "url_hash": "art-19-hash",
                    "original_url": "https://timesofindia.indiatimes.com/india-medical-ai-model"
                },
                "art-20": {
                    "title_en": "National Athletics Championship: Sprinters Shatter Records in 100m Dash",
                    "raw_title": "National Athletics Championship: Sprinters Shatter Records in 100m Dash",
                    "summary": "Thrilling photo finish witnesses new national records set in both men's and women's sprint categories.",
                    "content_en": "Thrilling photo finish witnesses new national records set in both men's and women's sprint categories. The winners have qualified for the upcoming international championships.",
                    "category": "Sports",
                    "tags": ["athletics", "sprint", "records", "sports"],
                    "image_url": "https://images.unsplash.com/photo-1476480862126-209bfaa8edc8?w=600&auto=format&fit=crop&q=60",
                    "author": "Udayavani Sports",
                    "is_breaking": False,
                    "source_id": "udayavani",
                    "status": "published",
                    "priority": 20,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "athletics-sprint-records-broken",
                    "url_hash": "art-20-hash",
                    "original_url": "https://www.udayavani.com/athletics-sprint-records-broken"
                },
                "art-21": {
                    "title_en": "Automotive Giant Announces New Multi-Billion Dollar EV Battery Factory in India",
                    "raw_title": "Automotive Giant Announces New Multi-Billion Dollar EV Battery Factory in India",
                    "summary": "The mega-factory aims to produce high-density lithium-ion cells, driving down costs of electric vehicles locally.",
                    "content_en": "The mega-factory aims to produce high-density lithium-ion cells, driving down costs of electric vehicles locally. The facility is expected to generate over 5,000 direct jobs in the region.",
                    "category": "Business",
                    "tags": ["ev", "battery", "factory", "business"],
                    "image_url": "https://images.unsplash.com/photo-1558441719-ff34b0524a24?w=600&auto=format&fit=crop&q=60",
                    "author": "Suvarna News Desk",
                    "is_breaking": True,
                    "source_id": "suvarna",
                    "status": "published",
                    "priority": 21,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "ev-battery-factory-announcement",
                    "url_hash": "art-21-hash",
                    "original_url": "https://kannada.asianetnews.com/ev-battery-factory-announcement"
                },
                "art-22": {
                    "title_en": "Himalayan Glacial Lakes Monitored via Satellite to Prevent Flooding Hazards",
                    "raw_title": "Himalayan Glacial Lakes Monitored via Satellite to Prevent Flooding Hazards",
                    "summary": "Real-time telemetry and satellite imaging track water levels to provide early warnings to mountain villages.",
                    "content_en": "Real-time telemetry and satellite imaging track water levels to provide early warnings to mountain villages. Scientists hope to expand the network to all high-risk lakes by year-end.",
                    "category": "Environment",
                    "tags": ["glacial", "himalayas", "satellite", "environment"],
                    "image_url": "https://images.unsplash.com/photo-1464822759023-fed622ff2c3b?w=600&auto=format&fit=crop&q=60",
                    "author": "PTI News Agency",
                    "is_breaking": False,
                    "source_id": "the_hindu",
                    "status": "published",
                    "priority": 22,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "glacial-lakes-satellite-monitoring",
                    "url_hash": "art-22-hash",
                    "original_url": "https://thehindu.com/glacial-lakes-satellite-monitoring"
                },
                "art-23": {
                    "title_en": "Global Trade Routes Redrawn as Arctic Shipping Lanes Remain Open Longer",
                    "raw_title": "Global Trade Routes Redrawn as Arctic Shipping Lanes Remain Open Longer",
                    "summary": "Milder winters allow cargo vessels to bypass traditional routes, cutting shipping transit times by 30%.",
                    "content_en": "Milder winters allow cargo vessels to bypass traditional routes, cutting shipping transit times by 30%. However, environmentalists express concern over the impact on Arctic ecosystems.",
                    "category": "World",
                    "tags": ["trade", "arctic", "shipping", "world"],
                    "image_url": "https://images.unsplash.com/photo-1507525428034-b723cf961d3e?w=600&auto=format&fit=crop&q=60",
                    "author": "Associated Press Bureau",
                    "is_breaking": False,
                    "source_id": "the_hindu",
                    "status": "published",
                    "priority": 23,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "arctic-shipping-trade-routes",
                    "url_hash": "art-23-hash",
                    "original_url": "https://thehindu.com/arctic-shipping-trade-routes"
                },
                "art-24": {
                    "title_en": "Traditional Folk Theatre Form 'Yakshagana' Enjoys Digital Revival",
                    "raw_title": "Traditional Folk Theatre Form 'Yakshagana' Enjoys Digital Revival",
                    "summary": "Online streaming platforms and social media groups bring coastal Karnataka's ancient art to global audiences.",
                    "content_en": "Online streaming platforms and social media groups bring coastal Karnataka's ancient art to global audiences. Troupe directors report record viewership from non-resident communities.",
                    "category": "Culture",
                    "tags": ["yakshagana", "theatre", "culture", "karnataka"],
                    "image_url": "https://images.unsplash.com/photo-1460661419201-fd4cecdf8a8b?w=600&auto=format&fit=crop&q=60",
                    "author": "Samaya Culture Desk",
                    "is_breaking": False,
                    "source_id": "toi",
                    "status": "published",
                    "priority": 24,
                    "published_at": datetime.now(timezone.utc),
                    "slug": "yakshagana-digital-revival",
                    "url_hash": "art-24-hash",
                    "original_url": "https://timesofindia.indiatimes.com/yakshagana-digital-revival"
                }
            },
            "review_queue": {},
            "pipeline_runs": {},
            "scheduler_logs": {},
            "health_check": {
                "health": {"ok": True}
            }
        }
        for index, article in enumerate(self._data["news_articles"].values()):
            article.setdefault("created_at", demo_uploaded_at)
            article.setdefault("published_at", demo_uploaded_at)
            article.setdefault(
                "original_published_at",
                demo_uploaded_at - timedelta(minutes=(index + 1) * 11),
            )
        
    def collection(self, name):
        return MockCollection(name, self._data)

    def get_all(self, references, field_paths=None, transaction=None):
        for ref in references:
            yield ref.get()

    def batch(self):
        return MockWriteBatch()

    def transaction(self):
        return self

_firestore_client = None
_firestore_client_mode = "uninitialized"
_firestore_last_error: str | None = None


def validate_firebase_credentials() -> None:
    """
    Validates that Firebase credentials exist and are properly formatted.
    Raises ValueError if configuration is invalid.
    """
    logger.info("Validating Firebase credentials...")
    
    project_id = settings.firebase_project_id
    client_email = settings.firebase_client_email
    private_key = settings.firebase_private_key
    
    logger.info(f"FIREBASE_PROJECT_ID configured: {bool(project_id)} (value: '{project_id}')")
    if client_email:
        parts = client_email.split("@")
        masked_email = f"{parts[0][:3]}...@{parts[1]}" if len(parts) > 1 else "invalid-email"
        logger.info(f"FIREBASE_CLIENT_EMAIL configured: True (value: '{masked_email}')")
    else:
        logger.info("FIREBASE_CLIENT_EMAIL configured: False")
        
    if private_key:
        clean_key = private_key.replace("\\n", "\n").strip("'\"").strip()
        has_begin = "BEGIN PRIVATE KEY" in clean_key
        has_end = "END PRIVATE KEY" in clean_key
        key_len = len(clean_key)
        
        payload = clean_key.replace("-----BEGIN PRIVATE KEY-----", "").replace("-----END PRIVATE KEY-----", "").strip()
        payload = payload.replace("\n", "").replace("\r", "")
        masked_payload = f"{payload[:15]}...{payload[-15:]}" if len(payload) > 30 else "too-short"
        
        logger.info(
            f"FIREBASE_PRIVATE_KEY configured: True (len={key_len}, BEGIN={has_begin}, END={has_end}, snippet='{masked_payload}')"
        )
    else:
        logger.info("FIREBASE_PRIVATE_KEY configured: False")

    if not project_id or not client_email or not private_key:
        missing = []
        if not project_id: missing.append("FIREBASE_PROJECT_ID")
        if not client_email: missing.append("FIREBASE_CLIENT_EMAIL")
        if not private_key: missing.append("FIREBASE_PRIVATE_KEY")
        raise ValueError(f"Missing required Firebase environment variables: {', '.join(missing)}")

    # Basic check for PEM format
    if "BEGIN PRIVATE KEY" not in private_key or "END PRIVATE KEY" not in private_key:
         raise ValueError("FIREBASE_PRIVATE_KEY is malformed: Missing BEGIN/END PRIVATE KEY headers.")


def init_db() -> None:
    """Initialize Firebase Admin SDK and Firestore client."""
    global _firestore_client, _firestore_client_mode, _firestore_last_error
    
    if not firebase_admin._apps:
        try:
            validate_firebase_credentials()
            
            # 1. Handle possible escaped newline characters
            private_key = settings.firebase_private_key.replace("\\n", "\n")
            
            # 2. Strip any accidental surrounding quotes that might have been added in Render
            private_key = private_key.strip("'\"")
            
            cred_dict = {
                "type": "service_account",
                "project_id": settings.firebase_project_id,
                "private_key": private_key,
                "client_email": settings.firebase_client_email,
                "token_uri": "https://oauth2.googleapis.com/token",
            }
            
            cred = credentials.Certificate(cred_dict)
            firebase_admin.initialize_app(cred)
            logger.info("Firebase Admin SDK initialized.")
        except Exception as e:
            logger.error(f"Failed to initialize Firebase Admin SDK: {e}")
            # Do not crash immediately, maybe we are running in tests with mocks
            pass
            
    try:
        if firebase_admin._apps:
            _firestore_client = firestore.client(database_id="default")
            _firestore_client_mode = "firestore"
            _firestore_last_error = None
            logger.info("Firestore client initialized with database_id='default'.")
            
            if settings.app_env == "development":
                # Quick verification query to trigger mock fallback early if quota is exceeded
                list(_firestore_client.collection("health_check").limit(1).stream())
                logger.info("Real Firestore connectivity verified successfully.")
    except Exception as e:
        logger.error(f"Failed to initialize Firestore client: {e}")
        _firestore_last_error = str(e)
        if settings.app_env == "development":
            logger.warning("Initializing Mock Firestore Client for local development fallback...")
            _firestore_client = MockFirestoreClient()
            _firestore_client_mode = "mock"
        else:
            raise e


def get_db() -> Generator[firestore.Client, None, None]:
    """FastAPI dependency that yields the Firestore client."""
    global _firestore_client, _firestore_client_mode, _firestore_last_error
    if _firestore_client is None:
        init_db()
    if settings.app_env == "development" and not isinstance(_firestore_client, MockFirestoreClient):
        try:
            list(_firestore_client.collection("health_check").limit(1).stream())
        except Exception as e:
            logger.warning("Firestore query failed: %s. Falling back to Mock Firestore Client.", e)
            _firestore_last_error = str(e)
            _firestore_client = MockFirestoreClient()
            _firestore_client_mode = "mock"
    yield _firestore_client


def get_firestore_client() -> firestore.Client:
    """Get the Firestore client directly for non-route usage."""
    global _firestore_client, _firestore_client_mode, _firestore_last_error
    if _firestore_client is None:
        init_db()
    if settings.app_env == "development" and not isinstance(_firestore_client, MockFirestoreClient):
        try:
            list(_firestore_client.collection("health_check").limit(1).stream())
        except Exception as e:
            logger.warning("Firestore query failed: %s. Falling back to Mock Firestore Client.", e)
            _firestore_last_error = str(e)
            _firestore_client = MockFirestoreClient()
            _firestore_client_mode = "mock"
    return _firestore_client


def get_database_runtime_status() -> dict:
    """Return lightweight runtime DB status for health/admin UI diagnostics."""
    return {
        "mode": _firestore_client_mode,
        "using_mock": isinstance(_firestore_client, MockFirestoreClient),
        "last_error": _firestore_last_error,
    }


def stream_query_with_timeout(query):
    """Stream a Firestore query with a bounded timeout when the client supports it."""
    timeout = max(float(settings.firestore_health_timeout_seconds), 0.1)
    try:
        return query.stream(timeout=timeout)
    except TypeError:
        return query.stream()


_query_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="firestore-query")


def query_to_list_with_timeout(query):
    """Collect a query result with a hard application-level timeout."""
    timeout = max(float(settings.firestore_health_timeout_seconds), 0.1)
    future = _query_executor.submit(lambda: list(stream_query_with_timeout(query)))
    try:
        return future.result(timeout=timeout + 0.5)
    except TimeoutError as exc:
        future.cancel()
        raise TimeoutError(f"Firestore query timed out after {timeout:.1f}s") from exc


def check_firestore_connectivity() -> None:
    """
    Checks if Firestore is accessible and the API is enabled.
    Raises specific errors for different failure modes to be caught during startup validation.
    """
    global _firestore_last_error
    try:
        client = get_firestore_client()
        if not client:
            raise RuntimeError("Firestore client could not be initialized (check credentials configuration).")
        
        # Attempt to read a single document to verify API access and permissions.
        query_to_list_with_timeout(client.collection("health_check").limit(1))
        _firestore_last_error = None
    except Exception as exc:
        _firestore_last_error = str(exc)
        if settings.app_env == "development":
            logger.warning("Firestore connectivity failed, but running in development mock fallback.")
            return

        err_str = str(exc)
        if "has not been used in project" in err_str or "is disabled" in err_str or "does not exist for project" in err_str:
            raise RuntimeError(
                f"Cloud Firestore API is DISABLED for project '{settings.firebase_project_id}'.\n"
                "ACTION REQUIRED: Go to the Firebase Console -> Select your project -> Click 'Create Database' "
                "under 'Firestore Database' to enable the API."
            ) from exc
        elif "Permission denied" in err_str or "403" in err_str:
            raise RuntimeError(
                f"Permission denied accessing Firestore for project '{settings.firebase_project_id}'.\n"
                "ACTION REQUIRED: Verify your FIREBASE_CLIENT_EMAIL matches the project and has Firestore access."
            ) from exc
        elif "quota" in err_str.lower() or "limit exceeded" in err_str.lower() or "resource_exhausted" in err_str.lower():
            raise RuntimeError(
                f"Firestore API quota exceeded for project '{settings.firebase_project_id}'.\n"
                "ACTION REQUIRED: Enable billing in the Firebase Console or wait for the daily quota to reset."
            ) from exc
        elif "project" in err_str.lower() and ("not found" in err_str.lower() or "invalid" in err_str.lower()):
            raise RuntimeError(
                f"Invalid or missing Firebase project: '{settings.firebase_project_id}'.\n"
                "ACTION REQUIRED: Verify FIREBASE_PROJECT_ID exactly matches your Google Cloud project."
            ) from exc
        else:
            raise RuntimeError(f"Firestore connectivity/auth failed: {err_str}") from exc


def ping_db() -> bool:
    """Return True if the database is reachable (used by healthcheck endpoints without crashing)."""
    try:
        check_firestore_connectivity()
        return True
    except Exception as exc:
        logger.error("Firestore ping failed: %s", exc)
        return False
