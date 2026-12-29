import { errorText, request } from "@/services/api";
import { currentInZone } from "@/store/calendar-data";
import type { Post } from "@/store/dashboard-data";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ArrowUpRight, BarChart3, CalendarDays, ChevronDown, Eye, Heart, LineChart, MessageSquare, PieChart, Radio, Share2, Target, TrendingUp, Users, X } from "lucide-react";
import { ProviderAnalytics } from './provider-analytics';
import { ChannelBadge } from "./create-post-page";
import type { Platform } from "@/store/dashboard-data";
import chipImage from "@/assets/analytics-post-chip.jpg";
import mountainsImage from "@/assets/analytics-post-mountains.jpg";
import robotImage from "@/assets/analytics-post-bot.jpg";
import "./analytics-page.css";

const channels: Platform[] = ["LinkedIn","Facebook","Instagram","X (Twitter)"];
const colors = ["#7860ff","#5c7ff6","#d661f0","#a384fa"];
const endDate=currentInZone().slice(0,10);
const monthRange={start:new Date(Date.parse(endDate)-29*86400000).toISOString().slice(0,10),end:endDate};
type ActivityPost=Pick<Post,"id"|"title"|"platform"|"selectedPlatforms"|"date"|"status"|"approval"|"reviewScore">;
type Range = typeof monthRange;
type ChartMode = "Trend" | "Daily" | "Share";
const dayMs = 86400000;
const compact = new Intl.NumberFormat("en", { notation:"compact", maximumFractionDigits:1 });
const exact = new Intl.NumberFormat("en");
const shortDate = new Intl.DateTimeFormat("en-US",{ month:"short",day:"numeric",timeZone:"UTC" });
const rangeDate = new Intl.DateTimeFormat("en-US",{ month:"short",day:"numeric",year:"numeric",timeZone:"UTC" });

function platformShares(values:number[]) {
  const sum=values.reduce((total,value)=>total+value,0);
  if(!sum)return values.map(()=>0);
  let running=0;
  return values.map(value=>{
    const before=Math.round(running/sum*100);
    running+=value;
    return Math.round(running/sum*100)-before;
  });
}

function smooth(points: [number,number][]) {
  return points.reduce((path,[x,y],i) => {
    if (!i) return `M ${x} ${y}`;
    const [previousX,previousY] = points[i-1];
    const middle = (previousX+x)/2;
    return path + ` C ${middle} ${previousY}, ${middle} ${y}, ${x} ${y}`;
  }, "");
}

function Sparkline({ color, shift }: {color:string; shift:number}) {
  const id = useId();
  const points: [number,number][] = [22,15,17,10,13,5,7].map((y,i)=>[i*13,Math.max(2,y+(i%2===0?shift:0))]);
  const curve = smooth(points);
  return <svg aria-hidden="true" viewBox="0 0 80 28" className="analytics-spark"><defs><linearGradient id={id} x2="0%" y2="100%"><stop stopColor={color} stopOpacity=".5"/><stop offset="1" stopColor={color} stopOpacity="0"/></linearGradient></defs><path d={curve+" L 78 28 L 0 28 Z"} fill={`url(#${id})`}/><path d={curve} fill="none" stroke={color} strokeWidth="1.8"/></svg>;
}

function AnalyticsDialog({ title, close, children }: {title:string; close:()=>void;children:ReactNode}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="dash-modal analytics-dialog" aria-label={title} onClose={close}>
    <header><h2>{title}</h2><button className="dash-icon-button" aria-label="Close dialog" onClick={close}><X/></button></header>
    {children}
  </dialog>;
}

function DateForm({ range, apply }: {range:Range; apply:(value:Range)=>void}) {
  const [dates,setDates] = useState(range);
  const [error,setError] = useState("");
  function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const span = (Date.parse(dates.end)-Date.parse(dates.start))/dayMs;
    if (!Number.isFinite(span) || span < 0 || span >= 366) { setError("Choose a valid date range of 366 days or fewer."); return; }
    apply(dates);
  }
  return <form className="dash-form" onSubmit={submit} onChange={()=>setError("")}>
    <div className="analytics-presets">{[7,30,90].map(days=><button key={days} type="button" onClick={()=>{
      const end = Date.parse(monthRange.end);
      setDates({start:new Date(end-(days-1)*dayMs).toISOString().slice(0,10),end:monthRange.end});
      setError("");
    }}>{"Last "+days+" days"}</button>)}</div>
    <label>Start date<input type="date" required value={dates.start} onChange={e=>setDates({...dates,start:e.target.value})}/></label>
    <label>End date<input type="date" required min={dates.start || undefined} value={dates.end} onChange={e=>setDates({...dates,end:e.target.value})}/></label>
    {error && <p role="alert">{error}</p>}
    <div className="dash-modal__buttons"><button type="submit" className="dash-primary">Apply date range</button></div>
  </form>;
}

function MetricChart({ mode, values, dates, platform, selectPlatform, share, total }: {
  mode:ChartMode; values:number[]; dates:number[]; platform:number; selectPlatform:(index:number)=>void; share:number[]; total:number;
}) {
  const id = useId();
  const [point,setPoint] = useState<number|null>(null);
  const shown = mode==="Daily" ? values.map((value,i)=>value-(values[i-1]??0)) : values;
  const peak = Math.max(...shown,1);
  const magnitude = 10**Math.floor(Math.log10(peak));
  const ceiling = Math.ceil(peak/magnitude*2)*magnitude/2;
  const last = shown.length-1;
  const barWidth = Math.min(14, 400 / shown.length);
  const selected = Math.min(point??last,last);
  const points: [number,number][] = shown.map((value,i)=>[52+(i/Math.max(last,1))*500,181-(value/ceiling)*147]);
  const curve = smooth(points);
  const [px,py]=points[selected];
  if(mode==="Share") return <div className="analytics-chart-share">{channels.map((channel,i)=><button className="analytics-share-row" key={channel} aria-pressed={i===platform} onClick={()=>selectPlatform(i)}><ChannelBadge channel={channel}/><span>{channel}</span><progress aria-label={channel+" share"} max={100} value={share[i]}/><strong>{share[i]}%</strong></button>)}</div>;
  return <div className="analytics-plot">
    <svg role="img" aria-label={mode==="Daily" ? "Dated posts per day" : "Cumulative dated posts"} viewBox="0 0 570 210">
      <defs><linearGradient id={id} x2="0%" y2="100%"><stop stopColor="#a357ff" stopOpacity=".63"/><stop offset="1" stopColor="#6128bd" stopOpacity=".1"/></linearGradient></defs>
      {[0,1,2,3,4,5].map(i=><g key={i}><line x1="52" x2="552" y1={181-i*29.4} y2={181-i*29.4}/><text x="44" y={185-i*29.4} textAnchor="end">{compact.format(ceiling*i/5)}</text></g>)}
      {points.map(([x],i)=> (i===last || i%Math.max(2,Math.ceil(points.length/7))===0) && <g key={i}><line x1={x} x2={x} y1="34" y2="181"/><text x={x} y="200" textAnchor={i===0?"start":i===last?"end":"middle"}>{shortDate.format(dates[i])}</text></g>)}
      {mode==="Trend" ? <><path d={curve+` L ${points[last][0]} 181 L 52 181 Z`} fill={`url(#${id})`}/><path className="analytics-trend" d={curve} vectorEffect="non-scaling-stroke"/></> :
        points.map(([x,y],i)=><rect key={i} x={x-barWidth/2} y={y} width={barWidth} height={181-y} rx="2" fill={`url(#${id})`}/>)}
      <line className="analytics-guide" x1={px} x2={px} y1={py} y2="181"/>
      <circle className="analytics-dot" cx={px} cy={py} r="4.8"/>
      {points.map(([x,y],i)=><circle key={i} className="analytics-chart-hit" onPointerEnter={()=>setPoint(i)} onClick={()=>setPoint(i)} cx={x} cy={y} r="13"/>)}
    </svg>
    <div className="analytics-chart-reader"><label>Inspect date <input type="range" min={0} max={Math.max(1,last)} value={selected} disabled={last===0} aria-valuetext={shortDate.format(dates[selected])+": "+exact.format(shown[selected])+" posts"} onChange={e=>setPoint(Number(e.target.value))}/></label><output>{shortDate.format(dates[selected])} <strong>{compact.format(shown[selected])}</strong></output><small>{compact.format(total)} total</small></div>
  </div>;
}

export function AnalyticsPage() {
  const [platform,setPlatform] = useState(0);
  const [range,setRange] = useState<Range>(monthRange);
  const [chart,setChart] = useState<ChartMode>("Trend");
  const [dialog,setDialog] = useState<"dates"|number|null>(null);
  const start=Date.parse(range.start);
  const span=(Date.parse(range.end)-start)/dayMs+1;
  const [records,setRecords]=useState<ActivityPost[]>([]);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState("");
  const [retry,setRetry]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    setLoading(true);setError("");
    request<{posts:ActivityPost[]}>("/analytics",{signal:controller.signal})
      .then(data=>setRecords(data.posts))
      .catch(failure=>{if(!controller.signal.aborted)setError(errorText(failure));})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return()=>controller.abort();
  },[retry]);
  const inRange=records.filter(post=>post.date&&post.date.slice(0,10)>=range.start&&post.date.slice(0,10)<=range.end);
  const matches=(post:ActivityPost,index:number)=>(post.selectedPlatforms??[post.platform]).includes(channels[index]);
  const platformPosts=records.filter(post=>matches(post,platform));
  const dated=inRange.filter(post=>matches(post,platform));
  const total=dated.length;
  const dates=Array.from({length:span},(_,i)=>start+i*dayMs);
  const dayCounts=new Map<string,number>();
  dated.forEach(post=>{const key=post.date.slice(0,10);dayCounts.set(key,(dayCounts.get(key)??0)+1);});
  let running=0;
  const values=dates.map(day=>running+=(dayCounts.get(new Date(day).toISOString().slice(0,10))??0));
  const totals=channels.map((_,i)=>inRange.filter(post=>matches(post,i)).length);
  const relative=platformShares(totals);
  const approved=platformPosts.filter(post=>post.approval==="Approved").length;
  const rate=platformPosts.length?Math.round(approved/platformPosts.length*100):0;
  const tiles=[
    {icon:Users,label:"Workspace Posts",value:platformPosts.length,color:"#9d62ff"},
    {icon:Target,label:"Drafts",value:platformPosts.filter(post=>post.status==="Draft").length,color:"#43c3ff"},
    {icon:Radio,label:"Scheduled in range",value:dated.filter(post=>post.status==="Scheduled").length,color:"#fa66bc"},
    {icon:Eye,label:"Approved",value:approved,color:"#a366ff"},
  ];
  const top=platformPosts.filter(post=>post.reviewScore!=null).sort((a,b)=>(b.reviewScore??0)-(a.reviewScore??0)).slice(0,3);
  const selectedPost=typeof dialog==="number"?top[dialog]:null;
  if(loading)return <p role="status">Loading workspace analytics…</p>;
  if(error)return <p role="alert">{error} <button className="dash-primary" onClick={()=>setRetry(value=>value+1)}>Retry</button></p>;

  return <div className="analytics-page">
    <div className="analytics-toolbar"><div className="analytics-tabs" role="group" aria-label="Filter by platform">{channels.map((channel,i)=><button key={channel} aria-pressed={i===platform} onClick={()=>setPlatform(i)}><ChannelBadge channel={channel}/>{channel==="X (Twitter)"?"X":channel}</button>)}</div>
      <button className="analytics-date" aria-haspopup="dialog" onClick={()=>setDialog("dates")}><CalendarDays/><span>{rangeDate.format(start)} – {rangeDate.format(Date.parse(range.end))}</span><ChevronDown/></button>
    </div>
    <section className="analytics-metrics" aria-label="Key metrics">{tiles.map(({icon:Icon,label,value,color})=><article key={label} style={{"--metric-color":color} as React.CSSProperties}><Icon/><h2>{label}</h2><strong>{compact.format(Math.round(value))}</strong><span>Workspace</span></article>)}</section>
    <div className="analytics-layout">
      <section className="analytics-panel analytics-performance" aria-labelledby="analytics-performance"><header><h2 id="analytics-performance">{chart==="Share"?"Post Share":"Dated Posts"}</h2><div className="analytics-chart-modes" role="group" aria-label="Chart view">{([[LineChart,"Trend"],[BarChart3,"Daily"],[PieChart,"Share"]] as const).map(([Icon,label])=><button key={label} aria-label={label} title={label} aria-pressed={label===chart} onClick={()=>setChart(label)}><Icon/></button>)}</div></header>
        <MetricChart key={range.start+range.end+chart} mode={chart} values={values} dates={dates} platform={platform} selectPlatform={setPlatform} share={relative} total={total}/>
      </section>
      <section className="analytics-panel analytics-breakdown" aria-labelledby="analytics-breakdown"><header><h2 id="analytics-breakdown">Activity by Platform</h2></header><div className="analytics-breakdown-body"><div className="analytics-ring" aria-label={rate+" percent approved"}><strong>{rate}%</strong><span>Approved</span></div><div>{channels.map((channel,i)=><button className="analytics-source" key={channel} aria-label={channel+", "+relative[i]+" percent"} aria-pressed={i===platform} onClick={()=>setPlatform(i)}><ChannelBadge channel={channel}/><span><i style={{width:relative[i]*1.6+"%",background:colors[i]}}/></span><small>{relative[i]}%</small></button>)}</div></div></section>
      <ProviderAnalytics platform={channels[platform]}/>
      <section className="analytics-panel analytics-posts" aria-labelledby="analytics-top-posts"><header><h2 id="analytics-top-posts">Top Reviewed Posts</h2><small>{channels[platform]}</small></header>
        {!top.length&&<p>No scored posts for this platform yet.</p>}
        {top.map((post,i)=><button className="analytics-post-row" key={post.id} onClick={()=>setDialog(i)}><span/><strong>{post.title}</strong><span>{post.reviewScore}/100</span></button>)}
      </section>
      <section className="analytics-panel analytics-comparison" aria-labelledby="analytics-comparison"><header><h2 id="analytics-comparison"><TrendingUp/> Platform Comparison</h2><small>Dated posts</small></header><div className="analytics-compare-bars">{channels.map((channel,i)=><button key={channel} aria-label={channel+", "+totals[i]+" posts"} aria-pressed={i===platform} title={channel+" · "+totals[i]} onClick={()=>setPlatform(i)}><span className="analytics-column" style={{height:totals[i]/Math.max(1,...totals)*100+"%"}}/><ChannelBadge channel={channel}/></button>)}</div></section>
    </div>
    {dialog==="dates" && <AnalyticsDialog title="Date range" close={()=>setDialog(null)}><DateForm range={range} apply={next=>{setRange(next);setDialog(null);}}/></AnalyticsDialog>}
    {selectedPost && <AnalyticsDialog title={selectedPost.title} close={()=>setDialog(null)}><p>Review score: {selectedPost.reviewScore}/100</p><p>{selectedPost.status} · {selectedPost.approval??"Awaiting review"}</p></AnalyticsDialog>}
  </div>;
}
