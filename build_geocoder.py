"""Streaming Kazakhstan OSM importer with spatially indexed district assignment."""
from __future__ import annotations
import argparse, gzip, json, math, sqlite3, time
from pathlib import Path
import osmium
from shapely.geometry import LineString, Polygon, Point
from shapely.ops import unary_union, polygonize
from shapely.strtree import STRtree
from geocoder_engine import BakeGeocoder

POI_KEYS = {"amenity","shop","tourism","leisure","healthcare","office","education"}
DISTRICT_PLACE = {"suburb","neighbourhood","quarter","city_block","residential"}
ROAD_TOLERANCE_M = 1.5

def metric_geometry(coords, simplify_m=ROAD_TOLERANCE_M):
    if len(coords)<2: return None
    lat=sum(p[1] for p in coords)/len(coords)
    sx=111320.0*math.cos(math.radians(lat)); sy=110574.0
    line=LineString([(x*sx,y*sy) for x,y in coords])
    return [[x/sx,y/sy] for x,y in line.simplify(simplify_m,preserve_topology=True).coords]

def grid_cell(lat,lon):
    return math.floor((lat+90)*100)*100000+math.floor((lon+180)*100)

def tags_dict(tags):
    return {t.k:t.v for t in tags}

class ImportHandler(osmium.SimpleHandler):
    def __init__(self, conn):
        super().__init__(); self.c=conn
        self.places=0; self.roads=0; self.boundaries=0; self.interpolated=0
        self.c.executescript("""
        CREATE TABLE IF NOT EXISTS _addr_nodes(osm_id INTEGER PRIMARY KEY, lat REAL, lon REAL, tags TEXT);
        CREATE TABLE IF NOT EXISTS _boundary_ways(osm_id INTEGER PRIMARY KEY, name TEXT, name_ru TEXT, name_kk TEXT, coords TEXT);
        CREATE TABLE IF NOT EXISTS _boundary_relations(osm_id INTEGER PRIMARY KEY, name TEXT, name_ru TEXT, name_kk TEXT, members TEXT);
        CREATE TABLE IF NOT EXISTS _interpolation_ways(osm_id INTEGER PRIMARY KEY, tags TEXT, nodes TEXT);
        CREATE TABLE IF NOT EXISTS districts(id INTEGER PRIMARY KEY, name TEXT, name_ru TEXT, name_kk TEXT, geometry TEXT, min_lat REAL, max_lat REAL, min_lon REAL, max_lon REAL);
        """)
    def insert_place(self, typ, oid, kind, tags, lat, lon, house="", street="", district="", city=""):
        name=tags.get("name",""); ru=tags.get("name:ru",""); kk=tags.get("name:kk",tags.get("name:kz",""))
        house=house or tags.get("addr:housenumber",""); street=street or tags.get("addr:street","")
        district=district or tags.get("addr:suburb",tags.get("addr:district",""))
        city=city or tags.get("addr:city",tags.get("is_in:city",""))
        address=" ".join(x for x in (street,house) if x)
        cur=self.c.execute("""INSERT OR IGNORE INTO places
        (osm_type,osm_id,kind,name,name_ru,name_kk,address,house_number,street,district,city,lat,lon,importance)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (typ,oid,kind,name,ru,kk,address,house,street,district,city,lat,lon,1.0 if name else 0.0))
        if cur.rowcount:
            pid=cur.lastrowid
            self.c.execute("INSERT OR IGNORE INTO place_grid(cell_id,place_id) VALUES(?,?)",(grid_cell(lat,lon),pid))
            self.places+=1
    def node(self,n):
        if not n.location.valid(): return
        t=tags_dict(n.tags); lat=n.location.lat; lon=n.location.lon
        if t.get("addr:housenumber"):
            self.insert_place("node",n.id,"house",t,lat,lon)
            self.c.execute("INSERT OR REPLACE INTO _addr_nodes VALUES(?,?,?,?)",(n.id,lat,lon,json.dumps(t,ensure_ascii=False)))
        elif any(t.get(k) for k in POI_KEYS):
            self.insert_place("node",n.id,"poi",t,lat,lon)
        elif t.get("place") in {"city","town","village","hamlet","suburb","neighbourhood"}:
            self.insert_place("node",n.id,"place",t,lat,lon)
    def way(self,w):
        t=tags_dict(w.tags)
        is_poi=any(t.get(k) for k in POI_KEYS)
        needs_geometry=bool(t.get("highway") or t.get("addr:interpolation") or
            t.get("boundary") in {"administrative","place"} or
            t.get("place") in DISTRICT_PLACE or t.get("addr:housenumber") or
            (t.get("building") and t.get("name")) or is_poi)
        if not needs_geometry: return
        coords=[]
        for nd in w.nodes:
            if nd.location.valid(): coords.append((nd.lon,nd.lat))
        if len(coords)<2: return
        if t.get("highway"):
            simp=metric_geometry(coords)
            if simp and len(simp)>1:
                self.c.execute("""INSERT INTO roads(osm_id,name,city,geometry,min_lat,max_lat,min_lon,max_lon)
                VALUES(?,?,?,?,?,?,?,?)""",(w.id,t.get("name",""),t.get("addr:city",""),
                json.dumps(simp,separators=(",",":")),min(p[1] for p in simp),max(p[1] for p in simp),
                min(p[0] for p in simp),max(p[0] for p in simp)))
                self.roads+=1
        if t.get("addr:interpolation"):
            self.c.execute("INSERT OR REPLACE INTO _interpolation_ways VALUES(?,?,?)",
                (w.id,json.dumps(t,ensure_ascii=False),json.dumps([nd.ref for nd in w.nodes])))
        if t.get("boundary") in {"administrative","place"} or t.get("place") in DISTRICT_PLACE:
            self.c.execute("INSERT OR REPLACE INTO _boundary_ways VALUES(?,?,?,?,?)",(w.id,t.get("name",""),t.get("name:ru",""),t.get("name:kk",t.get("name:kz","")),json.dumps(coords)))
        if t.get("addr:housenumber"):
            try:
                g=Polygon(coords) if coords[0]==coords[-1] and len(coords)>=4 else LineString(coords)
                p=g.centroid if g.is_valid else LineString(coords).centroid
                self.insert_place("way",w.id,"house",t,p.y,p.x)
            except Exception: pass
        elif (t.get("building") and t.get("name")) or any(t.get(k) for k in POI_KEYS):
            try:
                g=Polygon(coords) if coords[0]==coords[-1] else LineString(coords); p=g.centroid
                self.insert_place("way",w.id,"poi",t,p.y,p.x)
            except Exception: pass
    def relation(self,rel):
        t=tags_dict(rel.tags)
        if (t.get("boundary") in {"administrative","place"} or t.get("place") in DISTRICT_PLACE) and t.get("name"):
            members=[m.ref for m in rel.members if m.type=="w" and m.role in ("","outer")]
            if members:
                self.c.execute("INSERT OR REPLACE INTO _boundary_relations VALUES(?,?,?,?,?)",
                    (rel.id,t.get("name",""),t.get("name:ru",""),t.get("name:kk",t.get("name:kz","")),json.dumps(members)))

def build_districts(c):
    # Closed standalone boundaries and relation outer rings share one STRtree.
    geoms=[]; rows=[]
    for oid,name,ru,kk,raw in c.execute("SELECT osm_id,name,name_ru,name_kk,coords FROM _boundary_ways"):
        try:
            coords=json.loads(raw)
            if len(coords)>=4 and coords[0]==coords[-1]:
                poly=Polygon(coords)
                if poly.is_valid and not poly.is_empty:
                    geoms.append(poly); rows.append((name,ru,kk,str(oid),poly))
        except Exception: pass
    for oid,name,ru,kk,members in c.execute("SELECT * FROM _boundary_relations").fetchall():
        lines=[]
        for wid in json.loads(members):
            row=c.execute("SELECT coords FROM _boundary_ways WHERE osm_id=?",(wid,)).fetchone()
            if row:
                pts=json.loads(row[0])
                if len(pts)>1: lines.append(LineString(pts))
        if lines:
            try:
                for poly in polygonize(unary_union(lines)):
                    if poly.is_valid and not poly.is_empty:
                        geoms.append(poly); rows.append((name,ru,kk,str(oid),poly))
            except Exception: pass
    if not geoms: return 0
    tree=STRtree(geoms)
    for name,ru,kk,oid,g in rows:
        minx,miny,maxx,maxy=g.bounds
        c.execute("INSERT INTO districts(name,name_ru,name_kk,geometry,min_lat,max_lat,min_lon,max_lon) VALUES(?,?,?,?,?,?,?,?)",
            (name,ru,kk,json.dumps(g.__geo_interface__,ensure_ascii=False),miny,maxy,minx,maxx))
    c.execute("CREATE INDEX IF NOT EXISTS districts_bbox_idx ON districts(min_lat,max_lat,min_lon,max_lon)")
    c.commit()
    last_id=0
    while True:
        batch=c.execute("SELECT id,lat,lon FROM places WHERE id>? AND district='' ORDER BY id LIMIT 5000",(last_id,)).fetchall()
        if not batch: break
        for pid,lat,lon in batch:
            p=Point(lon,lat); found=None
            for ix in tree.query(p):
                geom=geoms[int(ix)]
                if geom.covers(p):
                    row=rows[int(ix)]; candidate=row[1] or row[0]
                    if candidate and (found is None or geom.area<found[0]): found=(geom.area,candidate)
            if found: c.execute("UPDATE places SET district=? WHERE id=?",(found[1],pid))
            last_id=pid
        c.commit()
    return len(geoms)

def interpolate_addresses(c):
    made=0
    for rawtags,rawnodes in c.execute("SELECT tags,nodes FROM _interpolation_ways").fetchall():
        tags=json.loads(rawtags); refs=json.loads(rawnodes)
        if len(refs)<2: continue
        a=c.execute("SELECT lat,lon,tags FROM _addr_nodes WHERE osm_id=?",(refs[0],)).fetchone()
        b=c.execute("SELECT lat,lon,tags FROM _addr_nodes WHERE osm_id=?",(refs[-1],)).fetchone()
        if not a or not b: continue
        ta=json.loads(a[2]); tb=json.loads(b[2])
        try: start=int(ta.get("addr:housenumber","").split("/")[0]); end=int(tb.get("addr:housenumber","").split("/")[0])
        except ValueError: continue
        step=2 if tags.get("addr:interpolation") in ("even","odd") else 1
        first=start+1
        if step==2 and first%2!=start%2: first+=1
        count=0
        for number in range(first,end,step):
            f=(number-start)/(end-start) if end!=start else 0
            lat=a[0]+(b[0]-a[0])*f; lon=a[1]+(b[1]-a[1])*f
            ht=dict(ta); ht.update({k:v for k,v in tags.items() if k.startswith("addr:")})
            ht["addr:housenumber"]=str(number)
            selfname=ht.get("name","")
            cur=c.execute("""INSERT OR IGNORE INTO places
            (osm_type,osm_id,kind,name,name_ru,name_kk,address,house_number,street,district,city,lat,lon,importance)
            VALUES('interpolation',?,'house',?,?,?,?,?,?,?,?,?,?,0)""",
            (int(refs[0])*1000000+number,selfname,ht.get("name:ru",""),ht.get("name:kk",""),
             " ".join(x for x in (ht.get("addr:street",""),str(number)) if x),str(number),
             ht.get("addr:street",""),ht.get("addr:suburb",""),ht.get("addr:city",""),lat,lon))
            if cur.rowcount:
                c.execute("INSERT OR IGNORE INTO place_grid(cell_id,place_id) VALUES(?,?)",(grid_cell(lat,lon),cur.lastrowid))
                made+=1; count+=1
            if count>=500: break
    c.commit()
    return made

def build(pbf:Path,output:Path):
    if not pbf.is_file(): raise FileNotFoundError(pbf)
    output.parent.mkdir(parents=True,exist_ok=True)
    if output.exists(): output.unlink()
    BakeGeocoder.create_database(output)
    c=sqlite3.connect(output)
    try:
        c.execute("PRAGMA synchronous=OFF")
        h=ImportHandler(c); h.apply_file(str(pbf),locations=True)
        c.commit()
        interpolated=interpolate_addresses(c)
        districts=build_districts(c)
        c.execute("DROP TABLE IF EXISTS _addr_nodes"); c.execute("DROP TABLE IF EXISTS _boundary_ways")
        c.execute("DROP TABLE IF EXISTS _boundary_relations"); c.execute("DROP TABLE IF EXISTS _interpolation_ways")
        c.execute("PRAGMA optimize"); c.commit()
        c.execute("VACUUM")
        counts={t:c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("places","roads","districts","place_grid")}
        print(json.dumps({"places_imported":h.places,"roads":h.roads,"districts":districts,
                          "interpolated_houses":interpolated,"counts":counts},ensure_ascii=False))
    finally: c.close()
    gz=output.with_suffix(output.suffix+".gz")
    with output.open("rb") as src, gzip.open(gz,"wb",compresslevel=6) as dst:
        while chunk:=src.read(1024*1024): dst.write(chunk)
    print(json.dumps({"database_bytes":output.stat().st_size,"gzip_bytes":gz.stat().st_size}))

def main():
    p=argparse.ArgumentParser(); p.add_argument("pbf",type=Path); p.add_argument("-o","--output",type=Path,default=Path("addresses.db"))
    a=p.parse_args(); start=time.monotonic(); build(a.pbf,a.output); print(f"elapsed_seconds={time.monotonic()-start:.1f}")
if __name__=="__main__": main()
