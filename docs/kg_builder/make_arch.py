import html, sys
NAVY,CREAM,PANEL,LINE,GREY,MID,TEAL,TEALBG,INDIGO,INDBG,AMBER,SAND,INK2="#1B2430","#F6F4EE","#FFFDF8","#DDD8CB","#4F5A67","#7A8491","#0F766E","#D3EAE4","#4338CA","#E4E2F8","#8A5A00","#DDD8CB","#2E3945"
o=[]
def t(x,y,s,size=24,w=400,fill=NAVY,a="middle"): o.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{w}" fill="{fill}" text-anchor="{a}">{html.escape(s)}</text>')
def box(x,y,w,h,fill,stroke,sw=2,dash=None,r=16):
    d=f' stroke-dasharray="{dash}"' if dash else ""; o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>')
def pill(cx,y,label,fill,tf=CREAM,w=None):
    w=w or len(label)*11.5+26; o.append(f'<rect x="{cx-w/2}" y="{y}" width="{w}" height="30" rx="15" fill="{fill}"/>'); t(cx,y+22,label,17,700,tf)
def arrow(d,c=NAVY,sw=3.5,dash=None,m="a"):
    ds=f' stroke-dasharray="{dash}"' if dash else ""; o.append(f'<path d="{d}" fill="none" stroke="{c}" stroke-width="{sw}"{ds} marker-end="url(#{m})"/>')
Y=250; H=230; MY=Y+H/2
# top-right: tools
box(1300,40,360,110,PANEL,MID,2.5,"9 6"); t(1480,88,"Query tools / MCP",26,700); t(1480,122,"for any agent (later)",22,400,GREY)
# row: input -> T1 -> structure -> T2 -> KG
box(0,Y,300,H,PANEL,NAVY,3); pill(150,Y-15,"INPUT LAYER",NAVY,w=170); t(150,MY-24,"Plain text first",28,700); t(150,MY+14,"Later: PDF, CSV,",24,400,INK2); t(150,MY+44,"JSON, uploads",24,400,INK2)
box(350,Y+25,260,H-50,"#FFFFFF",MID,2.5,"9 6"); pill(480,Y+10,"TRANSFORMER 1 · LLM",GREY,w=230); t(480,MY-6,"Extracts facts",28,700); t(480,MY+30,"using the ontology",24,400,INK2)
box(660,Y,340,H,PANEL,NAVY,3); pill(830,Y-15,"STRUCTURE LAYER",NAVY,w=200); t(830,MY-24,"Semi-structured JSON",28,700); t(830,MY+14,"proposed facts, source,",24,400,INK2); t(830,MY+44,"status: proposed",24,400,INK2)
box(1050,Y+25,260,H-50,"#FFFFFF",MID,2.5,"9 6"); pill(1180,Y+10,"TRANSFORMER 2 · CODE",GREY,w=240); t(1180,MY-18,"Validates, matches",26,700); t(1180,MY+14,"names, merges,",26,700); t(1180,MY+46,"flags conflicts",26,700)
box(1360,Y,300,H,TEALBG,TEAL,3.5); pill(1510,Y-15,"KNOWLEDGE GRAPH",TEAL,w=210); t(1510,MY-24,"Facts linked to",28,700,"#10312D"); t(1510,MY+10,"tables and views,",28,700,"#10312D"); t(1510,MY+46,"with provenance",24,400,"#10312D")
for a,b in ((300,347),(610,657),(1000,1047),(1310,1357)): arrow(f"M{a},{MY} H{b}")
# review badge on the structure->T2 arrow
pill(1024,Y-62,"REVIEW",AMBER,w=110); arrow(f"M1024,{Y-30} V{MY-14}",AMBER,3,"6 5","am")
t(1024,Y-76,"person approves",20,700,AMBER)
arrow(f"M1510,{Y-18} V160 H1480 V152",NAVY,3,None,"a")
# ontology band
OY=640; OH=300
box(0,OY,1660,OH,INDBG,INDIGO,3.5); pill(150,OY-15,"ONTOLOGY · THE COMMON LAYER",INDIGO,w=330)
t(830,OY+62,"Table or view is the centre. Everything connects to it within three steps.",28,700,"#2A2486")
chips=["Columns","Filters","Metrics","Glossary","Owners and teams","Jobs and schedules","Incidents","Classification"]
x=40
for c in chips:
    w=len(c)*13+36; box(x,OY+95,w,48,"#FFFFFF","#C7C4EE",2,None,24); t(x+w/2,OY+127,c,23,400,"#2A2486"); x+=w+14
box(40,OY+165,1580,100,"#FFFFFF",INDIGO,3,None,16); pill(170,OY+150,"NEW: TABLE TO TABLE",INDIGO,w=250)
t(830,OY+208,"Upstream (built from)  ·  Downstream (feeds)  ·  Joins (keys, type, cardinality)",28,700,"#2A2486")
t(830,OY+246,"For a view, upstream comes from its definition and health comes from its sources",22,400,INK2)
# ontology -> transformers and KG
for x,label,dx in ((480,"what to extract",0),(1180,"what is allowed",0),(1510,"validates",0)):
    arrow(f"M{x},{OY-3} V{Y+H+5}",INDIGO,3,"8 6","ai"); t(x+14,Y+H+70,label,20,700,INDIGO,"start")
defs=(f'<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{NAVY}"/></marker>'
      f'<marker id="am" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{AMBER}"/></marker>'
      f'<marker id="ai" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{INDIGO}"/></marker></defs>')
svg=f'<svg viewBox="0 -10 1660 970" width="1664" height="974" xmlns="http://www.w3.org/2000/svg" style="font-family:\'DM Sans\', Arial, sans-serif">{defs}{"".join(o)}</svg>'
sec=f'''<section style="background:#F6F4EE;color:#1B2430;font-family:'DM Sans', Arial, sans-serif;padding:40px 128px;display:flex;flex-direction:column;gap:6px;width:1920px;height:1080px;box-sizing:border-box;overflow:hidden">
<h1 style="font-size:46px;font-weight:700;line-height:1.1;margin:0">KG builder: from plain text to a knowledge graph</h1>
<p style="font-size:24px;color:#4F5A67;margin:0 0 8px">The ontology comes first. Anything that cannot reach a table goes to a review queue.</p>
{svg}
</section>'''
open(sys.argv[1],"w").write('<!doctype html><html><head><meta charset="utf-8"><link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;700&display=swap" rel="stylesheet"><style>html,body{margin:0;background:#fff}</style></head><body>'+sec+'</body></html>')
