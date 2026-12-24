"""Authenticated, local-only application review."""
import asyncio
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import Column, Integer, String, Text, JSON, select, create_engine, update
from sqlalchemy.orm import Session, declarative_base
from sqlalchemy.pool import StaticPool

from app.intelligence import rank,package,duplicate,review_flags,draft as compose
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


class Watch(Base):
    __tablename__='source_checks'
    url=Column(Text,primary_key=True)
    source=Column(String(32),index=True)
    due=Column(Integer,default=0)
    attempts=Column(Integer,default=0)


def choose(engine,source,urls,now):
    # Seed only recent URLs. Subsequently include all arrivals before the last checkpoint.
    with Session(engine) as db:
        existing=set(db.scalars(select(Watch.url).where(Watch.source==source)))
        first=next((n for n,u in enumerate(urls) if u in existing),0)
        for url in urls[:max(10,first)]:
            if url not in existing:
                db.add(Watch(url=url,source=source,due=0,attempts=0))
                existing.add(url)
        db.commit()
        pending=db.scalars(select(Watch.url).where(Watch.source==source,Watch.due<=now)
                           .order_by(Watch.due,Watch.url).limit(10)).all()
        for url in pending:
            w=db.get(Watch,url)
            w.attempts+=1
            w.due=now+min(86400,900*(2**min(7,w.attempts-1)))
        db.commit()
        return pending


class Decision(Base):
    __tablename__='review_events'
    id=Column(Integer,primary_key=True)
    listing_id=Column(Integer,index=True)
    stage=Column(String(24))
    recorded=Column(String(48))
    digest=Column(String(64))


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
    if scheduler and os.getenv("WAHA_RECOVERY_ENABLED")=="1":
        from app.intake.recovery import recover
        scheduler.add_job(recover,'interval',args=[app.state.webhook_handler],minutes=10,max_instances=1,coalesce=True)
    if scheduler and os.getenv('DISCOVERY_ENABLED') == '1' and os.getenv('USE_FAKES','').lower() != 'true':
        for source in SOURCES:
            scheduler.add_job(sync, 'interval', args=[app,source,True], minutes=60,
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
        from app.intake.recovery import health
        return {"counts":counts,"sources":sources,"waha":health()}


def csrf(request,auth):
    if not verify_csrf_token(request.headers.get('X-CSRF-Token',''),auth,get_session_secret()):
        raise HTTPException(403,'Invalid token')


def route_details(fields):
    body=fields["description"].split("Next job:")[0].split("Previous job:")[0]
    fields['description']=body
    fields['requirements']=fields['requirements'].split('Next job:')[0].split('Previous job:')[0]
    section=re.split(r"(?i)how to apply|application process",body)[-1].split("Need a professional CV")[0]
    urls=set(re.findall(r"https://(?:www\.)?rozee\.pk/[a-zA-Z0-9_-]+",section))
    if fields["method"] in ("review","whatsapp") and not fields['email']:
        fields['method']='review'
        if len(urls)==1 and re.search(r"(?i)apply online|application portal|applications online",section):
            fields['method']='portal'
            fields['portal']=urls.pop()
        elif re.search(r"(?i)\b(?:apply|(?:send|share|submit)\b[^.\n]{0,45}\b(?:CV|resume|application))\s+(?:directly\s+)?(?:via|through|on)\s+WhatsApp",section):
            fields['method']='whatsapp'
    fields['category']='education' if re.search(r'(?i)scholarship|studentship|fellowship',fields['title']) else 'work'
    return fields


def ingest(db, source, items):
    for item in items:
        url = item['url'].split('#')[0].split('?')[0].rstrip('/')
        if not url.startswith('https://'+('pintern.net/job/' if source=='pintern' else 'internpools.com/post/')):
            continue
        fields = {key:str(item.get(key) or '') for key in
                  ('title','company','description','email','subject','requirements','method','location')}
        route_details(fields)
        row = db.scalar(select(Listing).filter_by(url=url))
        if not row:
            row = Listing(source=source,url=url,status='new')
            if url.endswith('/paid-amazon-internship-at-shariq-enterprises'):
                row.status = 'interview'
            db.add(row)
        elif row.details != fields and row.status in ('prepared','approved'):
            row.status,row.draft,row.signature = 'shortlisted','',''
        row.details = fields


async def sync(app,source,scheduled=False):
    from app.discovery import discover
    lock = app.state.locks[source]
    if lock.locked():
        return
    async with lock:
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        try:
            opts={}
            now=int(datetime.now(timezone.utc).timestamp())
            if scheduled:
                opts["select_batch"]=lambda urls:choose(app.state.board_db,source,urls,now)
            items = await asyncio.to_thread(discover,source,limit=10,**opts)
            with Session(app.state.board_db) as db:
                ingest(db,source,items)
                if scheduled:
                    for item in items:
                        w=db.get(Watch,item['url'])
                        if w:
                            w.attempts=0
                            w.due=now+86400
                db.merge(Sync(source=source,message=f'{len(items)} checked · {getattr(items, "failed", 0)} failed · {stamp}'))
                db.commit()
        except Exception as exc:
            with Session(app.state.board_db) as db:
                db.merge(Sync(source=source,message=f'{type(exc).__name__} · retry needed · {stamp}'))
                db.commit()
            raise HTTPException(502,'Source unavailable. Existing jobs retained.') from exc


@board.get('/api/discovery/history/{key}')
def history(key:int,request:Request):
    with Session(request.app.state.board_db) as db:
        return [dict(stage=e.stage,recorded=e.recorded) for e in db.scalars(
            select(Decision).filter_by(listing_id=key).order_by(Decision.id.desc()))]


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
                             score=score,reason=reason,draft=row.draft,version=row.signature))
    return dict(jobs=jobs,sources=sources,csrf_token=generate_csrf_token(auth,get_session_secret()))


@board.post('/api/discovery/import')
async def manual(request:Request,auth=Depends(require_auth)):
    csrf(request,auth)
    return await import_one(request)


async def import_alert(request:Request):
    import secrets
    token=os.getenv("URL_IMPORT_TOKEN","")
    if not token or not secrets.compare_digest(request.headers.get("Authorization","").encode(),("Bearer "+token).encode()):
        raise HTTPException(403)
    return await import_one(request)


async def import_one(request):
    from app.discovery import discover_by_url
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


def fingerprint(row,profile,draft):
    return hashlib.sha256(json.dumps([row.details,profile.model_dump(mode='json'),draft,hashlib.sha256(package(row,profile)).hexdigest()],
                                      sort_keys=True).encode()).hexdigest()


@board.post('/api/discovery/{key}/{action}')
async def decide(key:int,action:str,request:Request,auth=Depends(require_auth)):
    csrf(request,auth)
    payload=await request.json() if request.headers.get('content-type','').startswith('application/json') and await request.body() else {}
    if not isinstance(payload,dict):
        raise HTTPException(422)
    profile=request.app.state.profile
    with Session(request.app.state.board_db) as db:
        row=db.get(Listing,key)
        if not row:
            raise HTTPException(404)
        if row.status=='interview' or (row.status=='applied' and action!='interview'):
            raise HTTPException(409,'Already applied. Reapplication blocked.')
        statuses={'shortlist':'shortlisted','reject':'rejected','prepare':'prepared','approve':'approved','interview':'interview','applied':'applied'}
        if action not in statuses:
            raise HTTPException(404)
        d=row.details
        draft,signature='',''
        if action=='prepare':
            if d['method'] in ('portal','whatsapp'):
                raise HTTPException(409,'Follow the original listing instructions manually.')
            if d['method']=='walk-in':
                raise HTTPException(409,'Walk-in only. Bring your documents.')
            track=str(payload.get('track','')).strip()
            if len(track)>90 or any(c in track for c in '\r\n'):
                raise HTTPException(422,'Invalid track')
            if re.search(r'(?i)\btracks?\b',d['requirements']+' '+d['subject']) and not track:
                raise HTTPException(422,'Choose a track first')
            title=track or d['title']
            subject=('Application – '+track) if track else d['subject'] or 'Application – '+title
            draft=compose(profile,d,title,subject)
            try:
                signature=fingerprint(row,profile,draft)
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from exc
        if action=='approve':
            if not row.signature or payload.get('version')!=row.signature:
                raise HTTPException(409,'Review the current draft before approval')
            flags=review_flags(profile,d)
            if flags:
                raise HTTPException(409,' / '.join(flags))
            previous=db.scalars(select(Listing).where(Listing.id!=key,Listing.status.in_(['approved','interview','applied'])))
            if any(duplicate(r.details,d) for r in previous):
                raise HTTPException(409,'Potential duplicate of an approved or previously applied role')
            if row.status!='prepared' or row.signature!=fingerprint(row,profile,row.draft):
                raise HTTPException(409,'Prepare an up-to-date draft first')
            if not re.fullmatch(r'[^\s@,;]+@[^\s@,;]+\.[\w-]+',d['email']) or d['method']!='email':
                raise HTTPException(409,'Manual recipient review required')
            draft,signature=row.draft,row.signature
        result=db.execute(update(Listing).where(Listing.id==key,Listing.status==row.status,
            Listing.signature==row.signature).values(status=statuses[action],draft=draft,signature=signature))
        db.add(Decision(listing_id=key,stage=statuses[action],recorded=datetime.now(timezone.utc).isoformat(),digest=signature))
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

