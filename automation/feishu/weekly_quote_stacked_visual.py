#!/usr/bin/env python3
"""Private aggregate-only SVG acceptance preview of the exact requested design.

No customer identifiers or row-level data, no publication, no chart data writes.
Native Feishu styling is deliberately not asserted from the CLI data schema.
"""
import html
from decimal import Decimal as D
from weekly_quote_live_chart import matches_live,pending_live,dec,AMOUNT_FIELD
from weekly_quote_review import PENDING_AMOUNT,TOTAL_AMOUNT

def aggregate(rows,kpis):
    by={week:[] for week in kpis}
    for week,_,_,f in rows:
        by[week].append(f)
    out=[]
    for week,group in sorted(by.items()):
        active=[r for r in group if matches_live(r)]
        pending=[r for r in group if pending_live(r)]
        fx=dec(kpis[week].get("Reporting KRW Per USD"))
        if fx is None or fx<=0:
            raise ValueError("WEEKLY_VISUAL_REPORTING_RATE_MISSING")
        def known(records,field):
            nums=[v for r in records if (v:=dec(r.get(field))) is not None]
            return (sum(nums,D(0)) if nums else None,len(records)-len(nums))
        v,vm=known(active,AMOUNT_FIELD)
        t,tm=known(active+pending,TOTAL_AMOUNT)
        # The total is a point only when EVERY included price is known.
        # Keep the known subtotal for the text explanation, never for the dashed line.
        out.append(dict(week=week,active=len(active),pending=len(pending),verified=v,
                        total=t if tm==0 else None,total_known=t,
                        verified_missing=vm,total_missing=tm,fx=fx))
    return out

def render_svg(data):
    if len(data)!=5:
        raise ValueError("WEEKLY_VISUAL_EXPECT_FIVE_WEEKS")
    width,height=960,500
    x0,x1,y0,y1=75,860,75,355
    cmax=max(5,max(r["active"]+r["pending"] for r in data))
    cmax=((cmax+4)//5)*5
    def plotted(r,key):
        if key=="total" and r["total_missing"]:
            return None
        return r[key]
    vals=[plotted(r,key)*r["fx"]/1000 for r in data for key in ("verified","total")
          if plotted(r,key) is not None]
    vmax=max([D(1),*vals])
    vmax=float(vmax)*1.16
    xs=[x0+(x1-x0)*(i+.5)/5 for i in range(5)]
    def cy(n):return y1-(y1-y0)*n/cmax
    def my(v,fx):return y1-(y1-y0)*float(v*fx/1000)/vmax
    def esc(v):return html.escape(str(v))
    def text(x,y,s,fill="#334155",size=13,anchor="middle"):
        return f'<text x="{x:.1f}" y="{y:.1f}" fill="{fill}" font-size="{size}" text-anchor="{anchor}">{esc(s)}</text>'
    out=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="Arial, sans-serif"><rect width="100%" height="100%" fill="white"/>',
         text(480,27,"Weekly Quote - verified / pending",size=21),
         text(75,52,"Count",anchor="start"),text(860,52,"M KRW",anchor="end")]
    for i in range(6):
        yy=y1-(y1-y0)*i/5
        out.append(f'<path d="M{x0} {yy:.1f}H{x1}" stroke="#e2e8f0"/>')
        out.extend([text(x0-9,yy+4,f"{cmax*i/5:g}",anchor="end"),text(x1+8,yy+4,f"{vmax*i/5:.1f}",anchor="start")])
    for x,r in zip(xs,data):
        for value,bottom,color in [(r["active"],0,"#5387c6"),(r["pending"],r["active"],"#edb85b")]:
            if value:
                out.append(f'<rect x="{x-35:.1f}" y="{cy(bottom+value):.1f}" width="70" height="{cy(bottom)-cy(bottom+value):.1f}" fill="{color}"/>')
                out.append(text(x,(cy(bottom)+cy(bottom+value))/2+4,value,fill="#ffffff" if bottom==0 and color=="#5387c6" else "#664300"))
        out.append(text(x,y1+22,r["week"][5:]))
        if r["total_missing"]:
            out.append(text(x,y1+43,f"{r['total_missing']} unpriced",fill="#a16207",size=12))
    for key,color,dash in [("verified","#c85568",""),("total","#e4a32c",' stroke-dasharray="8 5"')]:
        points=[]
        for x,r in zip(xs,data):
            v=plotted(r,key)
            if v is None:
                points.append(None)
                continue
            yy=my(v,r["fx"])
            points.append((x,yy))
        # A missing amount is a gap, never a fabricated zero or connected point.
        seg=[]
        for point in [*points,None]:
            if point is not None:
                seg.append(point)
            elif seg:
                if len(seg)>1:
                    path="M"+" L".join(f"{x:.1f} {y:.1f}" for x,y in seg)
                    out.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="3"{dash}/>')
                seg=[]
        for point,r in zip(points,data):
            if point is None:continue
            x,yy=point
            value=r[key]
            krw=value*r["fx"]/1000
            out.append(f'<circle cx="{x:.1f}" cy="{yy:.1f}" r="4" fill="{color}"/>')
            out.append(text(x,yy+(-9 if key=="total" else 17),f"{krw:.1f} ({value:.1f}k USD)",fill=color,size=11))
    for x,label,color,dash in [(90,"Verified count","#5387c6",""),(290,"Pending count","#edb85b",""),(485,"Verified amount","#c85568",""),(680,"Complete total","#e4a32c",' stroke-dasharray="8 5"')]:
        out.append(f'<path d="M{x} 445h27" stroke="{color}" stroke-width="5"{dash}/>')
        out.append(text(x+33,449,label,size=13,anchor="start"))
    out.append(text(480,478,"Total = verified + pending; any missing price suppresses that week\u0027s dashed point.",size=12))
    out.append("</svg>")
    return "\n".join(out)
