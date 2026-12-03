"""Search released notes using bounded typo correction and varied teaching themes."""
from dataclasses import dataclass
from itertools import groupby

from domain import input as parse, notebooks, specimens
from runtime.errors import BusinessError


@dataclass(frozen=True)
class Query:
    text:str
    words:tuple
    contact:bool
    topic:str|None
    limit:int

    @classmethod
    def read(cls,body):
        text=parse.text(body["query"],"search phrase",110)
        words=parse.terms(text)
        if not 1<=len(words)<=14:
            raise BusinessError("Use one to fourteen search terms",400)
        topic=body.get("theme")
        if topic is not None:
            topic=parse.code(topic,"teaching theme")
        return cls(text,words,parse.flag(body.get("contact",False)),topic,
                   parse.whole(body.get("limit",5),"search results",1,25))


def distance(left,right):
    previous=list(range(len(right)+1))
    older=None
    for row,x in enumerate(left,1):
        current=[row]
        for column,y in enumerate(right,1):
            change=int(x!=y)
            value=min(previous[column]+1,current[-1]+1,previous[column-1]+change)
            if older is not None and column>1 and x==right[column-2] and y==left[row-2]:
                value=min(value,older[column-2]+1)
            current.append(value)
        older,previous=previous,current
    return previous[-1]


def similarity(word,token):
    if word==token:
        return 1
    if min(len(word),len(token))<4 or abs(len(word)-len(token))>2:
        return 0
    errors=distance(word,token)
    if errors==1:
        return .57
    return .24 if errors==2 and min(len(word),len(token))>=7 else 0


def phrases(conn,edition):
    rows=conn.execute(
        "SELECT x.entry,x.specimen_revision,n.specimen,n.notebook,n.version,n.theme,n.title,n.excerpt,n.source_line,"
        "n.minutes,n.status,w.token,w.weight FROM edition_entries x JOIN notebook_entries n ON n.id=x.entry "
        "JOIN edition_terms w ON w.edition=x.edition AND w.entry=x.entry WHERE x.edition=? ORDER BY x.entry,w.token",
        (edition,),
    )
    for _key,chunk in groupby(rows,lambda item:item["entry"]):
        entries=list(chunk)
        yield entries[0],[(row["token"],row["weight"]) for row in entries]


def score(words,token_weights):
    contributions=[max((similarity(word,term)*weight for term,weight in token_weights),default=0)
                   for word in words]
    raw=sum(contributions)
    return raw/(len(words)+.1) + .25*sum(x>0 for x in contributions)


def order(conn,edition,query):
    """Return the whole candidate order the first search fixes for later pages."""
    selected=[]
    exact=conn.execute("SELECT serial FROM specimens WHERE serial=?",(query.text.upper(),)).fetchone()
    for row,tokens in phrases(conn,edition):
        physical=specimens.get(conn,row["specimen"])
        if physical["revision"]!=row["specimen_revision"] or not specimens.allows(physical,query.contact):
            continue
        if not notebooks.indexable(conn,dict(row,id=row["entry"])) or (query.topic and row["theme"]!=query.topic):
            continue
        if exact and exact["serial"]!=row["specimen"]:
            continue
        fit=25.0 if exact else score(query.words,tokens)
        if fit:
            selected.append({"entry":row["entry"],"serial":row["specimen"],"title":row["title"],
                             "theme":row["theme"],"notebook":row["notebook"],"version":row["version"],
                             "excerpt":row["excerpt"],"line":row["source_line"],"minutes":row["minutes"],
                             "label":physical["label"],"condition":physical["condition"],
                             "revision":physical["revision"],"relevance":round(fit,7)})
    selected.sort(key=lambda row:(-row["relevance"],row["serial"],row["notebook"]))
    diverse=[]
    seen_themes=set()
    for item in selected:
        if item["theme"] not in seen_themes:
            diverse.append(item)
            seen_themes.add(item["theme"])
    chosen={item["entry"] for item in diverse}
    diverse.extend(item for item in selected if item["entry"] not in chosen)
    return diverse


def rank(conn,edition,query):
    return order(conn,edition,query)[:query.limit]


def current(conn):
    item=conn.execute("SELECT * FROM editions WHERE state='active'").fetchone()
    if item is None:
        raise BusinessError("No approved search edition is online",503)
    return item


def search(conn,body,_role):
    query=Query.read(body)
    active=current(conn)
    ordered=order(conn,active["code"],query)
    key=conn.execute(
        "INSERT INTO searches(edition,query,contact,focus,limit_rows) VALUES(?,?,?,?,?)",
        (active["code"],query.text,query.contact,query.topic,query.limit),
    ).lastrowid
    conn.executemany("INSERT INTO search_candidates VALUES(?,?,?,?,?)",
                     [(key,i,r["entry"],r["relevance"],r["revision"]) for i,r in enumerate(ordered,1)])
    matches=ordered[:query.limit]
    conn.executemany("INSERT INTO search_hits VALUES(?,?,?,?,?,1)",
                     [(key,r["entry"],i,r["relevance"],r["revision"]) for i,r in enumerate(matches,1)])
    conn.execute("INSERT INTO search_pages VALUES(?,1,?,?)",
                 (key,len(matches),int(len(ordered)>len(matches))))
    return {"search":key,"edition":active["code"],"generation":active["generation"],"matches":matches,
            "page":1,"has_more":len(ordered)>len(matches)}


def usable(conn,entry,contact,revision):
    note=notebooks.row(conn,entry)
    physical=specimens.get(conn,note["specimen"])
    if physical["revision"]!=revision or not specimens.allows(physical,contact):
        return None
    if not notebooks.indexable(conn,note):
        return None
    return note,physical


def shown(conn,key,page):
    return {notebooks.row(conn,item["entry"])["specimen"]
            for item in conn.execute("SELECT entry FROM search_hits WHERE search=? AND page<?",(key,page))}


def match(note,physical,relevance):
    return {"entry":note["id"],"serial":note["specimen"],"title":note["title"],
            "theme":note["theme"],"notebook":note["notebook"],"version":note["version"],
            "excerpt":note["excerpt"],"line":note["source_line"],"minutes":note["minutes"],
            "label":physical["label"],"condition":physical["condition"],
            "revision":physical["revision"],"relevance":relevance}


def recorded_page(conn,key,original,page,stored,online):
    matches=[]
    for item in conn.execute(
        "SELECT entry,score,specimen_revision FROM search_hits WHERE search=? AND page=? ORDER BY rank",
        (key,page),
    ):
        found=usable(conn,item["entry"],bool(original["contact"]),item["specimen_revision"])
        if found and online:
            matches.append(match(*found,item["score"]))
    return {"search":key,"edition":original["edition"],"page":page,"matches":matches,
            "has_more":bool(stored["has_more"])}


def continuation(conn,body,_role):
    key=parse.whole(body["search"],"discovery receipt",1,10**9)
    page=parse.whole(body["page"],"discovery page",2,10**9)
    original=parse.one(conn.execute("SELECT * FROM searches WHERE id=?",(key,)),"discovery receipt")
    stored=conn.execute("SELECT * FROM search_pages WHERE search=? AND page=?",(key,page)).fetchone()
    if stored:
        online=original["edition"]==current(conn)["code"]
        return recorded_page(conn,key,original,page,stored,online)
    issued=conn.execute("SELECT * FROM search_pages WHERE search=? ORDER BY page DESC LIMIT 1",(key,)).fetchone()
    if issued is None or issued["page"]!=page-1:
        raise BusinessError("Search pages must be requested in their fixed order")
    active=current(conn)
    if original["edition"]!=active["code"]:
        raise BusinessError("This discovery receipt belongs to a superseded search edition")
    contact=bool(original["contact"])
    limit=original["limit_rows"]
    seen=shown(conn,key,page)
    chosen=[]
    cursor=issued["cursor"]
    remaining=conn.execute("SELECT * FROM search_candidates WHERE search=? AND position>? ORDER BY position",
                           (key,cursor)).fetchall()
    leftover=False
    for slot in remaining:
        if len(chosen)==limit:
            leftover=True
            break
        cursor=slot["position"]
        found=usable(conn,slot["entry"],contact,slot["specimen_revision"])
        if found is None or found[0]["specimen"] in seen:
            continue
        seen.add(found[0]["specimen"])
        chosen.append(match(*found,slot["score"]))
    if leftover:
        for slot in remaining:
            if slot["position"]<=cursor:
                continue
            found=usable(conn,slot["entry"],contact,slot["specimen_revision"])
            if found and found[0]["specimen"] not in seen:
                break
        else:
            leftover=False
    start=conn.execute("SELECT max(rank) FROM search_hits WHERE search=?",(key,)).fetchone()[0] or 0
    conn.executemany("INSERT INTO search_hits VALUES(?,?,?,?,?,?)",
                     [(key,r["entry"],start+i,r["relevance"],r["revision"],page)
                      for i,r in enumerate(chosen,1)])
    conn.execute("INSERT INTO search_pages VALUES(?,?,?,?)",(key,page,cursor,int(leftover)))
    return {"search":key,"edition":original["edition"],"generation":active["generation"],
            "page":page,"matches":chosen,"has_more":leftover}


def receipt(conn,body,_role):
    key=parse.whole(body["search"],"discovery receipt",1,10**9)
    original=parse.one(conn.execute("SELECT * FROM searches WHERE id=?",(key,)),"discovery receipt")
    active=current(conn)
    online=original["edition"]==active["code"]
    entries=conn.execute("SELECT entry,rank,score,specimen_revision FROM search_hits WHERE search=? ORDER BY rank",
                         (key,)).fetchall()
    recorded=[]
    for row in entries:
        available=online and usable(conn,row["entry"],bool(original["contact"]),row["specimen_revision"]) is not None
        recorded.append({"entry":row["entry"],"rank":row["rank"],"score":row["score"],
                         "available":available})
    return {"search":key,"edition":original["edition"],"requires_refresh":online is False,
            "recorded":recorded}
