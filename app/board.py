"""Authenticated, local-only application review."""
import asyncio
import hashlib
import io
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph
from sqlalchemy import Column, Integer, String, Text, JSON, select, create_engine, update
from sqlalchemy.orm import Session, declarative_base
from sqlalchemy.pool import StaticPool

from app.api.routers import require_auth, verify_csrf_token, generate_csrf_token, get_session_secret

Base = declarative_base()
board = APIRouter(dependencies=[Depends(require_auth)])
SOURCES = ('pintern','internpools')


class Listing(Base):
    __tablename__ = 'discovery_listings'
    id = Column(Integer, primary_key=True)
    url = Column(Text, unique=True, nullable=False)
    source = Column(String(32))
    details = Column(JSON)
    status = Column(String(24), default='new')
    draft = Column(Text, default='')
    signature = Column(String(64), default='')


class Sync(Base):
    __tablename__ = 'discovery_health'
    source = Column(String(32), primary_key=True)
    message = Column(Text)


def setup_board(app, scheduler, engine):
    if engine is None:
        engine = create_engine('sqlite://', poolclass=StaticPool,
                               connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    app.state.board_db = engine
    app.state.locks = {s: asyncio.Lock() for s in SOURCES}
    if os.getenv('DISCOVERY_ENABLED') == '1' and os.getenv('USE_FAKES','').lower() != 'true':
        for source in SOURCES:
            scheduler.add_job(sync, 'interval', args=[app,source], minutes=60,
                              max_instances=1, coalesce=True, jitter=90)


def metrics(request:Request):
    import secrets
    from sqlalchemy import func
    token=os.getenv("DISCOVERY_METRICS_TOKEN","")
    if not token or not secrets.compare_digest(request.headers.get("Authorization","").encode(),("Bearer "+token).encode()):
        raise HTTPException(403)
    with Session(request.app.state.board_db) as db:
        counts=dict(db.execute(select(Listing.status,func.count()).group_by(Listing.status)).all())
        sources=dict.fromkeys(SOURCES,"Not yet synced")
        sources.update({r.source:r.message for r in db.scalars(select(Sync))})
        return {"counts":counts,"sources":sources}


def csrf(request,auth):
    if not verify_csrf_token(request.headers.get('X-CSRF-Token',''),auth,get_session_secret()):
        raise HTTPException(403,'Invalid token')


def rank(profile, item):
    text = (item['title']+' '+item['description']).lower()
    skills = [s for group in profile.skills.model_dump().values() for s in group]
    hits = sorted({s for s in skills if s and re.search(r'(?<!\w)'+re.escape(s.lower())+r'(?!\w)',text)})
    fit = any(f.lower() in text for f in profile.matching.target_fields if f)
    early = bool(re.search(r'intern|trainee|junior|graduate',item['title'],re.I))
    senior = bool(re.search(r'senior|principal|director',item['title'],re.I))
    score = min(100,20 + 10*min(5,len(hits)) + 15*fit + 15*early)
    reason = ('Profile matches: '+', '.join(hits[:6])) if hits else 'Check requirements manually'
    if senior:
        score = max(0,score-20)
        reason += ' · Check seniority'
    if early:
        reason += ' · Early career'
    if fit:
        reason += ' · Target field'
    return score, reason


def ingest(db, source, items):
    for item in items:
        url = item['url'].split('#')[0].split('?')[0].rstrip('/')
        if not url.startswith('https://'+('pintern.net/job/' if source=='pintern' else 'internpools.com/post/')):
            continue
        fields = {key:str(item.get(key) or '') for key in
                  ('title','company','description','email','subject','requirements','method','location')}
        row = db.scalar(select(Listing).filter_by(url=url))
        if not row:
            row = Listing(source=source,url=url,status='new')
            if url.endswith('/paid-amazon-internship-at-shariq-enterprises'):
                row.status = 'interview'
            db.add(row)
        elif row.details != fields and row.status in ('prepared','approved'):
            row.status,row.draft,row.signature = 'shortlisted','',''
        row.details = fields


async def sync(app,source):
    from app.discovery import discover
    lock = app.state.locks[source]
    if lock.locked():
        return
    async with lock:
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        try:
            items = await asyncio.to_thread(discover,source,limit=10)
            with Session(app.state.board_db) as db:
                ingest(db,source,items)
                db.merge(Sync(source=source,message=f'{len(items)} checked · {getattr(items, "failed", 0)} failed · {stamp}'))
                db.commit()
        except Exception as exc:
            with Session(app.state.board_db) as db:
                db.merge(Sync(source=source,message=f'{type(exc).__name__} · retry needed · {stamp}'))
                db.commit()
            raise HTTPException(502,'Source unavailable. Existing jobs retained.') from exc


@board.get('/')
def home():
    return FileResponse(Path(__file__).parent/'web/discovery.html',headers={'Cache-Control':'no-store'})


@board.get('/api/discovery')
def index(request:Request,auth=Depends(require_auth)):
    jobs=[]
    with Session(request.app.state.board_db) as db:
        sources = dict.fromkeys(SOURCES,'Not yet synced')
        sources.update({r.source:r.message for r in db.scalars(select(Sync))})
        for row in db.scalars(select(Listing).order_by(Listing.id.desc())):
            score,reason=rank(request.app.state.profile,row.details)
            jobs.append(dict(row.details,id=row.id,url=row.url,source=row.source,status=row.status,
                             score=score,reason=reason,draft=row.draft))
    return dict(jobs=jobs,sources=sources,csrf_token=generate_csrf_token(auth,get_session_secret()))


@board.post('/api/discovery/import')
async def manual(request:Request,auth=Depends(require_auth)):
    from app.discovery import discover_by_url
    csrf(request,auth)
    body=await request.json()
    url=body.get("url") if isinstance(body,dict) else None
    if not isinstance(url,str) or len(url)>600:
        raise HTTPException(422,"Provide a listing URL")
    source='internpools' if url.startswith('https://internpools.com/') else 'pintern'
    async with request.app.state.locks[source]:
        try:
            item=await asyncio.to_thread(discover_by_url,url.strip())
        except Exception as exc:
            raise HTTPException(422,"Use a readable Pintern or InternPools listing URL") from exc
        with Session(request.app.state.board_db) as db:
            ingest(db,item['source'],[item])
            db.commit()
    return {'ok':True}


@board.post('/api/discovery/sync/{source}')
async def refresh(source:str,request:Request,auth=Depends(require_auth)):
    csrf(request,auth)
    if source not in SOURCES:
        raise HTTPException(404)
    await sync(request.app,source)
    return {'ok':True}


def package(row,profile):
    body=row.details
    text=(body['title']+' '+body['description']).lower()
    styles=getSampleStyleSheet()
    output=io.BytesIO()
    story=[]
    def line(value,style='BodyText'):
        if value and 'TODO' not in value:
            story.append(Paragraph(escape(value),styles[style]))
    line(profile.name,'Title')
    line(' | '.join([profile.email,profile.phone,profile.location]))
    for link in profile.links.values():
        line(link)
    line('Education','Heading2')
    for e in profile.education:
        line(' | '.join([e.degree,e.school,e.years]))
    skills=[s for group in profile.skills.model_dump().values() for s in group]
    line('Skills','Heading2')
    line(', '.join(sorted(skills,key=lambda s:s.lower() not in text)))
    for role in profile.experience:
        line(' · '.join(str(role[k]) for k in ('title','company','years') if role.get(k)),'Heading2')
        for detail in role.get('bullets',[])[:4]:
            line(detail)
    for project in sorted(profile.projects,key=lambda p:-sum(t.lower() in text for t in p.tech+p.tags))[:3]:
        line(project.name,'Heading2')
        line(', '.join(project.tech))
        for bullet in project.bullets[:3]:
            line(bullet)
    SimpleDocTemplate(output,invariant=1).build(story)
    return output.getvalue()


def fingerprint(row,profile,draft):
    return hashlib.sha256(json.dumps([row.details,profile.model_dump(mode='json'),draft],
                                      sort_keys=True).encode()).hexdigest()


@board.post('/api/discovery/{key}/{action}')
async def decide(key:int,action:str,request:Request,auth=Depends(require_auth)):
    csrf(request,auth)
    payload=await request.json() if request.headers.get('content-type','').startswith('application/json') and await request.body() else {}
    profile=request.app.state.profile
    with Session(request.app.state.board_db) as db:
        row=db.get(Listing,key)
        if not row:
            raise HTTPException(404)
        if row.status=='interview':
            raise HTTPException(409,'Already interviewed. Reapplication blocked.')
        statuses={'shortlist':'shortlisted','reject':'rejected','prepare':'prepared','approve':'approved','interview':'interview'}
        if action not in statuses:
            raise HTTPException(404)
        d=row.details
        draft,signature='',''
        if action=='prepare':
            if d['method']=='walk-in':
                raise HTTPException(409,'Walk-in only. Bring your documents.')
            track=str(payload.get('track','')).strip()
            if len(track)>90 or any(c in track for c in '\r\n'):
                raise HTTPException(422,'Invalid track')
            if 'track' in (d['requirements']+d['subject']).lower() and not track:
                raise HTTPException(422,'Choose a track first')
            title=track or d['title']
            subject=('Application – '+track) if track else d['subject'] or 'Application – '+title
            links='\n'.join(v for v in profile.links.values() if v.startswith('https://'))
            skills = [s for group in profile.skills.model_dump().values() for s in group
                      if re.search(r'(?<!\w)'+re.escape(s)+r'(?!\w)',d['description'],re.I)]
            evidence = 'My relevant skills include '+', '.join(skills[:4])+'. ' if skills else ''
            draft=(f"To: {d['email'] or 'Verify recipient'}\nSubject: {subject}\n\nDear Hiring Team,\n\n"
                   f"I am applying for {title}. {evidence}Please find my CV attached for your review.\n{links}\n\n"
                   f"Kind regards,\n{profile.name}")
            signature=fingerprint(row,profile,draft)
        if action=='approve':
            if row.status!='prepared' or row.signature!=fingerprint(row,profile,row.draft):
                raise HTTPException(409,'Prepare an up-to-date draft first')
            if not re.fullmatch(r'[^\s@,;]+@[^\s@,;]+\.[\w-]+',d['email']) or d['method']!='email':
                raise HTTPException(409,'Manual recipient review required')
            draft,signature=row.draft,row.signature
        result=db.execute(update(Listing).where(Listing.id==key,Listing.status==row.status,
            Listing.signature==row.signature).values(status=statuses[action],draft=draft,signature=signature))
        if not result.rowcount:
            raise HTTPException(409,'Reload to review changes')
        db.commit()
    return {'status':statuses[action],'sent':False}


@board.get('/api/discovery/{key}/cv')
def download(key:int,request:Request):
    with Session(request.app.state.board_db) as db:
        row=db.get(Listing,key)
        if not row:
            raise HTTPException(404)
        return Response(package(row,request.app.state.profile),media_type='application/pdf',
                        headers={'Cache-Control':'no-store','Content-Disposition':'inline; filename="CV.pdf"'})

