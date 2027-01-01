import { errorText, request, send } from "@/services/api";
import { useEffect, useRef, useState, type DragEvent, type FormEvent, type ReactNode } from "react";
import { ArrowRight, Bot, CalendarDays, CalendarRange, Check, ChevronLeft, ChevronRight, Clock3, Grip, List, Plus, Sparkles } from "lucide-react";
import sheet from "@/assets/studio-library.png";
import { AutomationPanel } from './automation-panel';
import { PublishingStatus } from './publishing-status';
import { ChannelBadge } from "./create-post-page";
import { addDays, currentInZone, dateKey, dayFromKey, displayDate, monthName } from "@/store/calendar-data";
import type { Platform, Post } from "@/store/dashboard-data";
import "./content-calendar-page.css";

const mainModes = [["Calendar",CalendarDays],["Timeline",CalendarRange],["List",List],["AI Plan",Bot]] as const;
type MainMode = typeof mainModes[number][0];
type CalendarMode = "Month" | "Week" | "Day";
type ActiveDialog = { kind:"post"; post:Post }  | { kind:"queue" } | { kind:"pool" };
const weekdays = ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"];
const channelColor:Record<Platform,string> = {LinkedIn:"#10d6f2","X (Twitter)":"#9356fc",Instagram:"#f649bc",Facebook:"#297bff"};
const labels:Record<string,string> = {"calendar-sample-15":"AI Tools","calendar-sample-19":"Dev Setup","calendar-sample-22":"Career Tips"};
const sampleCovers:Record<string,number> = {"calendar-sample-15":0,"calendar-sample-19":7,"calendar-sample-22":1,"calendar-pool-agents":0,"calendar-pool-python":7,"calendar-pool-voice":2,"calendar-pool-stack":4};

type PlanSlot = { post_id:string; title:string; local_time:string; timezone:string };
type ScheduleEntry = { post_id:string; due_at:string; status:string };
type SchedulePreferences = { timezone:string; days:number[]; times:string[]; dailyLimit:number; weeklyLimit:number };

function CalendarDialog({title,close,children}:{title:string;close:()=>void;children:ReactNode}) {
  const element = useRef<HTMLDialogElement>(null);
  useEffect(() => { element.current?.showModal(); }, []);
  return <dialog className="dash-modal calendar-dialog" ref={element} aria-label={title} onClose={close}>
    <header><h2>{title}</h2><button className="dash-icon-button" aria-label="Close dialog" onClick={close}><span aria-hidden="true">×</span></button></header>
    {children}
  </dialog>;
}

function CalendarCover({post,index}:{post:Post;index:number}) {
  const media=post.composer?.media?.find(item=>item.kind==="image" && !item.id.startsWith("sample-"));
  if(media) return <span className="calendar-cover"><img src={"/api/v1/media/"+encodeURIComponent(media.id)} alt="" style={{width:"100%",height:"100%",objectFit:"cover"}}/></span>;
  const artwork = post.composer?.media?.find(media=>media.artwork!==undefined)?.artwork ?? sampleCovers[post.id] ?? index % 8;
  return <span className="calendar-cover" aria-hidden="true"><span className="calendar-cover-art" style={{backgroundImage:`url(${sheet})`,backgroundPosition:`${(artwork % 4)*100/3}% ${artwork < 4 ? 0 : 100}%`}}/></span>;
}

export function ContentCalendarPage({ posts, savePosts, openComposer, notify, canSchedule, refresh }:{
  refresh:()=>Promise<unknown>;
  canSchedule:(platform:Post["platform"])=>boolean;posts:Post[];savePosts:(posts:Post[])=>Promise<void>;openComposer:(post:Post)=>void;notify:(message:string)=>void;
}) {
  const [mode,setMode] = useState<MainMode>("Calendar");
  const [zoom,setZoom] = useState<CalendarMode>("Month");
  const [selected,setSelected] = useState(()=>currentInZone().slice(0,10));
  const [dragDay,setDragDay] = useState<string|null>(null);
  const [dialog,setDialog] = useState<ActiveDialog|null>(null);
  const [error,setError] = useState("");
  const [planning,setPlanning] = useState(false);
  const [plan,setPlan] = useState<PlanSlot[]>([]);
  const [preferences,setPreferences] = useState<SchedulePreferences|null>(null);
  const [planError,setPlanError] = useState("");
  const [cadence,setCadence] = useState("");
  const [chosen,setChosen] = useState<string[]|null>(null);
  const [scheduleEntries,setScheduleEntries] = useState<ScheduleEntry[]>([]);
  const calendarZone = preferences?.timezone ?? "Asia/Karachi";
  const formatLocalTime = new Intl.DateTimeFormat("sv-SE", {
    timeZone:calendarZone, dateStyle:"short", timeStyle:"short", hourCycle:"h23",
  });
  const day = dayFromKey(selected);
  const dueByPost = new Map(scheduleEntries.filter(entry=>entry.status!=="cancelled").map(entry=>[entry.post_id,entry.due_at]));
  const all = posts.map(post=>{
    const due = dueByPost.get(post.id);
    if (!due || post.status!=="Scheduled") return post;
    return {...post,date:formatLocalTime.format(new Date(due)).replace(" ","T"),timezone:calendarZone};
  });
  const scheduled = all.filter(post=>post.status === "Scheduled" && post.date).sort((a,b)=>a.date.localeCompare(b.date));
  const dated = all.filter(post=>post.status !== "Draft" && post.date);
  const pool = all.filter(post=>post.status === "Draft");
  const eligible = pool.filter(post=>post.approval==="Approved" && !schedulingError(post));
  const selectedIds = eligible.map(post=>post.id).filter(id=>chosen===null || chosen.includes(id));

  useEffect(()=>{
    const controller = new AbortController();
    void request<{preferences:SchedulePreferences;entries:ScheduleEntry[]}>("/scheduling",{signal:controller.signal})
      .then(response=>{setPreferences(response.preferences);setScheduleEntries(response.entries);})
      .catch(failure=>{if(!controller.signal.aborted) setPlanError(errorText(failure));});
    return ()=>controller.abort();
  },[posts]);

  async function makePlan(apply:boolean) {
    setMode("AI Plan");
    setPlanError("");
    if (planning || !selectedIds.length) return;
    setPlanning(true);
    try {
      const slots = await send<PlanSlot[]>(apply ? "/scheduling/apply" : "/scheduling/plan", {post_ids:selectedIds,cadence:cadence||null});
      if (apply) {
        setPlan([]);
        await refresh();
        setSelected(slots[0].local_time.slice(0,10));
        setMode("Calendar");
        notify(slots.length + (slots.length===1 ? " post scheduled." : " posts scheduled."));
      } else setPlan(slots);
    } catch(failure) { setPlanError(errorText(failure)); }
    finally { setPlanning(false); }
  }

  async function savePreferences(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const saved = await send<SchedulePreferences>("/scheduling/preferences", {
        timezone:String(form.get("zone")).trim(), days:form.getAll("day").map(Number),
        times:String(form.get("times")).split(",").map(value=>value.trim()),
        dailyLimit:Number(form.get("daily")), weeklyLimit:Number(form.get("weekly")),
      },"PUT");
      setPreferences(saved);
      setPlan([]);
      setPlanError("");
      notify("Publishing preferences saved.");
    } catch(failure) { setPlanError(errorText(failure)); }
  }

  const through = dateKey(addDays(day,7));
  const queue = scheduled.filter(post=>post.date.slice(0,10)>=selected && post.date.slice(0,10)<=through);
  const first = new Date(day.getFullYear(),day.getMonth(),1);
  const offset = (first.getDay()+6)%7;
  const count = new Date(day.getFullYear(),day.getMonth()+1,0).getDate();
  const monthDays = Array.from({length:Math.ceil((offset+count)/7)*7},(_,index)=>addDays(first,index-offset));
  const weekStart = addDays(day,-((day.getDay()+6)%7));
  const weekDays = Array.from({length:7},(_,index)=>addDays(weekStart,index));
  const dates = zoom==="Month" ? monthDays : zoom==="Week" ? weekDays : [day];
  const monthPrefix = selected.slice(0,7);
  const periodPosts = dated.filter(post=>post.date.startsWith(monthPrefix)).sort((a,b)=>a.date.localeCompare(b.date));
  const todayKey = currentInZone(calendarZone).slice(0,10);

  function shift(delta:number) {
    if (zoom === "Month" || mode !== "Calendar") {
      const end = new Date(day.getFullYear(),day.getMonth()+delta+1,0);
      setSelected(dateKey(new Date(end.getFullYear(),end.getMonth(),Math.min(day.getDate(),end.getDate()))));
    } else setSelected(dateKey(addDays(day,delta*(zoom==="Week" ? 7 : 1))));
  }
  function open(next:ActiveDialog) { setError(""); setDialog(next); }
  function edit(post:Post) { open({kind:"post",post}); }
  function startPost() {
    const date = selected >= todayKey ? selected : dateKey(addDays(dayFromKey(todayKey),1));
    openComposer({id:crypto.randomUUID(),title:"",body:"",platform:"LinkedIn",date:"",status:"Draft",timezone:preferences?.timezone ?? "Asia/Karachi",composer:{html:"",media:[],activeMedia:"",date,time:"17:00"}});
  }
  function schedulingError(post:Post) {
    if(post.approval==="Pending") return "Approve this draft in Content Studio first.";
    if((post.selectedPlatforms ?? [post.platform]).some(platform=>!canSchedule(platform))) return "A selected platform is missing scheduling permission.";
    return "";
  }
  async function place(post:Post,date:string,time:string) {
    const timestamp = `${date}T${time}`;
    const zone = post.timezone ?? preferences?.timezone ?? "Asia/Karachi";
    const restriction = schedulingError(post);
    if(restriction) return restriction;
    if (!date || !time || timestamp <= currentInZone(zone)) return "Choose a future time to schedule this post.";
    try { await savePosts([{...post,date:timestamp,status:"Scheduled",timezone:zone,composer:post.composer ? {...post.composer,date,time} : undefined}]);
    } catch(failure){return errorText(failure);}
    setSelected(date);
    notify(post.status==="Scheduled" ? "Post rescheduled." : "Post scheduled.");
    return "";
  }
  function beginDrag(event:DragEvent,post:Post) {
    event.dataTransfer.setData("application/x-socialagent-calendar",post.id);
    event.dataTransfer.effectAllowed="move";
  }
  async function maybeDrop(event:DragEvent,date:string) {
    event.preventDefault(); setDragDay(null);
    const post=all.find(item=>item.id===event.dataTransfer.getData("application/x-socialagent-calendar"));
    if (post && post.status!=="Published") { const message=await place(post,date,post.date.slice(11,16)||"17:00"); if(message) notify(message); }
  }
  const nav = <div className="calendar-navigation">
    <button className="calendar-arrow" aria-label={`Previous ${zoom.toLowerCase()}`} onClick={()=>shift(-1)}><ChevronLeft/></button>
    <button className="calendar-arrow" aria-label={`Next ${zoom.toLowerCase()}`} onClick={()=>shift(1)}><ChevronRight/></button>
    <h2>{monthName(day)}</h2><button className="calendar-today" onClick={()=>setSelected(todayKey)}>Today</button>
    {mode==="Calendar" && <div className="calendar-segment" aria-label="Calendar range" role="group">{(["Month","Week","Day"] as const).map(value=><button key={value} aria-pressed={zoom===value} onClick={()=>setZoom(value)}>{value}</button>)}</div>}
  </div>;

  function queueRows(items:Post[]) {
    return <div className="calendar-queue-list">{items.length ? items.map((post,index)=><button key={post.id} className="calendar-queue-row" onClick={()=>edit(post)} draggable={post.status!=="Published"} onDragStart={event=>beginDrag(event,post)}>
      <CalendarCover post={post} index={index}/><ChannelBadge channel={post.platform}/>
      <span className="calendar-queue-copy"><strong>{post.title}</strong><small><Clock3/>{displayDate(post.date)} <em data-status={post.status}>{post.status}</em></small></span>
      <Grip className="calendar-grip" aria-hidden="true"/>
    </button>) : <p className="calendar-empty">No posts in this period.</p>}</div>;
  }
  function poolCards(items:Post[]) {
    return <div className="calendar-pool-grid">{items.length ? items.map((post,index)=><button key={post.id} className="calendar-pool-card" onClick={()=>edit(post)} draggable onDragStart={event=>beginDrag(event,post)}>
      <CalendarCover post={post} index={index}/><span><ChannelBadge channel={post.platform}/><strong>{post.title}</strong><Grip aria-hidden="true"/></span>
    </button>) : <p className="calendar-empty">Create or save a draft to fill your content pool.</p>}</div>;
  }

  return <div className="calendar-page">
    <div className="calendar-toolbar"><div className="calendar-segment" role="group" aria-label="Calendar views">{mainModes.map(([value,Icon])=><button key={value} aria-pressed={mode===value} onClick={()=>setMode(value)}><Icon/>{value}</button>)}</div>
      <div className="calendar-actions"><button className="dash-primary" onClick={startPost}><Plus/>Add Post</button><button className="calendar-outline" onClick={()=>void makePlan(false)}>Auto Schedule <Sparkles/></button></div></div>
    <div className="calendar-layout"><div className="calendar-primary">
      <section className="dash-panel calendar-board" aria-label="Content schedule">
        {nav}
        {mode==="Calendar" && <>
          {zoom!=="Day" && <div className="calendar-weekdays" aria-hidden="true">{weekdays.map(item=><span key={item}>{item}</span>)}</div>}
          <div className={`calendar-grid-v2 calendar-grid-v2--${zoom.toLowerCase()}`}>
            {dates.map(date=>{
              const key=dateKey(date);
              const items=dated.filter(post=>post.date.startsWith(key)).sort((a,b)=>a.date.localeCompare(b.date));
              const label=date.toLocaleDateString("en-US",{month:"long",day:"numeric",year:"numeric"});
              return <div key={key} className={`calendar-day ${date.getMonth()!==day.getMonth()?"is-outside":""} ${selected===key?"is-selected":""} ${dragDay===key?"is-drop":""}`} onDragOver={event=>{if(event.dataTransfer.types.includes("application/x-socialagent-calendar")){event.preventDefault();setDragDay(key);}}} onDragLeave={event=>{if(!event.currentTarget.contains(event.relatedTarget as Node|null))setDragDay(null);}} onDrop={event=>maybeDrop(event,key)}>
                <button className="calendar-date" aria-label={label} aria-pressed={selected===key} onClick={()=>setSelected(key)}>{zoom==="Day"?label:date.getDate()}</button>
                {items.slice(0,zoom==="Month"?2:undefined).map(post=><button key={post.id} className="calendar-event" aria-label={post.title} onClick={()=>edit(post)} draggable={post.status!=="Published"} onDragStart={event=>beginDrag(event,post)}><ChannelBadge channel={post.platform}/><span>{labels[post.id]??post.title}</span>{zoom!=="Month"&&<small>{displayDate(post.date)}</small>}</button>)}
                {zoom==="Month"&&items.length>2&&<button className="calendar-more" onClick={()=>{setSelected(key);setZoom("Day");}}>+{items.length-2} more</button>}
                {zoom==="Day"&&!items.length&&<p className="calendar-empty">No posts scheduled for this day.</p>}
              </div>;
            })}
          </div>
          <div className="calendar-legend">{Object.entries(channelColor).map(([name,color])=><span key={name}><i style={{background:color}}/>{name}</span>)}<span><i/>Scheduled</span><span><Check/>Published</span></div>
        </>}
        {mode==="Timeline" && <div className="calendar-timeline">{periodPosts.length ? [...new Set(periodPosts.map(post=>post.date.slice(0,10)))].map(key=><section key={key}><h3>{dayFromKey(key).toLocaleDateString("en-US",{weekday:"short",month:"short",day:"numeric"})}</h3>{queueRows(periodPosts.filter(post=>post.date.startsWith(key)))}</section>) : <p className="calendar-empty">No posts in this month.</p>}</div>}
        {mode==="List" && queueRows(periodPosts)}
        {mode==="AI Plan" && <div className="calendar-plan-view"><h3>AI Scheduling Plan</h3>{eligible.length ? <fieldset><legend>Approved drafts</legend>{eligible.map(post=>
          <label key={post.id}><input type="checkbox" checked={selectedIds.includes(post.id)} onChange={event=>{
            setChosen(event.currentTarget.checked ? [...selectedIds,post.id] : selectedIds.filter(id=>id!==post.id));
            setPlan([]);
          }}/>{post.title}</label>)}</fieldset> : <p>Approve drafts in Content Studio and enable their social profiles to make a plan.</p>}
          {eligible.length>1 && <label>Distribution <select value={cadence} onChange={event=>{setCadence(event.target.value);setPlan([]);}}>
            <option value="">Next available slots</option><option value="daily">Daily</option>
            <option value="weekly">Weekly</option><option value="monthly">Monthly</option>
          </select></label>}
          {planError && <p role="alert">{planError}</p>}
          {plan.length>0 && <ul>{plan.map(slot=><li key={slot.post_id}>{slot.title} · {displayDate(slot.local_time)} ({slot.timezone})</li>)}</ul>}
          <div className="dash-modal__buttons"><button className="calendar-outline" disabled={planning||!selectedIds.length} onClick={()=>void makePlan(false)}>Preview slots</button>
          <button className="dash-primary" disabled={planning||!plan.length} onClick={()=>void makePlan(true)}>{planning?"Working…":"Schedule selected drafts"}</button></div>
          {preferences && <details><summary>Publishing preferences</summary><form className="dash-form" onSubmit={savePreferences}>
            <label>Time zone<input name="zone" defaultValue={preferences.timezone} required/></label>
            <fieldset><legend>Publishing days</legend>{weekdays.map((label,index)=><label key={label}><input name="day" type="checkbox" value={index} defaultChecked={preferences.days.includes(index)}/>{label}</label>)}</fieldset>
            <label>Preferred times (24-hour, comma-separated)<input name="times" defaultValue={preferences.times.join(", ")} required/></label>
            <label>Daily limit<input name="daily" type="number" min="1" max="24" defaultValue={preferences.dailyLimit} required/></label>
            <label>Weekly limit<input name="weekly" type="number" min="1" max="168" defaultValue={preferences.weeklyLimit} required/></label>
            <button className="calendar-outline">Save preferences</button>
          </form></details>}</div>}
      </section>
      <section className="dash-panel calendar-pool"><header className="calendar-heading"><CalendarDays/><h2>Content Pool <small>(Drag & Drop to Schedule)</small></h2><button className="calendar-link" onClick={()=>open({kind:"pool"})}>View All <ArrowRight/></button></header>{poolCards(pool.slice(0,4))}</section>
    </div><aside className="calendar-side">
      <section className="dash-panel calendar-queue"><header className="calendar-heading"><CalendarDays/><h2>Upcoming Queue <small>(Next 7 Days)</small></h2><button className="calendar-link" onClick={()=>open({kind:"queue"})}>View All <ArrowRight/></button></header>{queueRows(queue.slice(0,3))}</section>
      <AutomationPanel view="calendar"/><PublishingStatus titles={Object.fromEntries(posts.map(post=>[post.id,post.title]))} refresh={refresh}/>
      <section className="dash-panel calendar-suggestions"><header className="calendar-heading"><Sparkles/><h2>AI Scheduling Suggestions</h2></header><div className="calendar-suggestions-body"><ul><li><Check/> <strong>{scheduled.length}</strong> posts in your workspace schedule</li><li><Check/> Drag a draft onto a date to schedule it</li><li><Check/> <strong>{pool.length}</strong> drafts available in the Content Pool</li></ul><div className="calendar-hologram" aria-hidden="true"><CalendarDays/><Check/></div></div><button className="calendar-outline" onClick={()=>void makePlan(false)}>Preview AI Plan <Sparkles/></button></section>
    </aside></div>
    {dialog && <CalendarDialog title={dialog.kind==="post"?dialog.post.title:dialog.kind==="queue"?"Upcoming Queue":"Content Pool"} close={()=>setDialog(null)}>
      {dialog.kind==="queue" && queueRows(scheduled.filter(post=>post.date.slice(0,10)>=selected))}
      {dialog.kind==="pool" && poolCards(pool)}
      {dialog.kind==="post" && <div className="calendar-post-dialog">
        <p>{dialog.post.body || "This post has no description yet."}</p>
        <p><ChannelBadge channel={dialog.post.platform}/> {dialog.post.platform} · {dialog.post.status}</p>
        {dialog.post.status!=="Published" && <form className="dash-form" onSubmit={async (event:FormEvent<HTMLFormElement>)=>{
          event.preventDefault();const data=new FormData(event.currentTarget);
          const message=await place(dialog.post,String(data.get("date")),String(data.get("time"))); if(message) setError(message); else setDialog(null);
        }}>
          <label>Schedule date<input name="date" type="date" defaultValue={dialog.post.date.slice(0,10)||selected} required/></label>
          <label>Schedule time<input name="time" type="time" defaultValue={dialog.post.date.slice(11,16)||"17:00"} required/></label>
          {error&&<p className="calendar-error" role="alert">{error}</p>}
          <button className="dash-primary">{dialog.post.status==="Scheduled"?"Reschedule":"Schedule post"}</button>
        </form>}
        <div className="calendar-dialog-actions"><button className="dash-text-button" onClick={()=>openComposer(dialog.post)}>Edit in Create Post</button>
        {dialog.post.status==="Scheduled"&&<button className="dash-text-button" onClick={()=>void savePosts([{...dialog.post,date:"",status:"Draft"}]).then(()=>{setDialog(null);notify("Post moved to the content pool.");}).catch(failure=>setError(errorText(failure)))}>Move to content pool</button>}</div>
      </div>}
    </CalendarDialog>}
  </div>;
}
