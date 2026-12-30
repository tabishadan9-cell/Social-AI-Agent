import { useEffect, useState, type FormEvent } from "react";
import { errorText, request, send } from "@/services/api";

type Config = {
  name:string; description:string; goal:string; platform:string; account_id:string; content_type:string; content_format:string;
  count:number; frequency:string; weekdays:number[]; month_day:number; interval_days:number;
  timezone:string; start_time:string; publish_time:string|null; mode:string; images:boolean;
  memory:boolean; analytics:boolean; missed:string; retries:number;
};
type Rule = {id:string;config:Config;enabled:boolean;next_at:string|null};
type Run = {id:string;rule_id:string;status:string;workflow_status?:string;due_at:string;error:string|null;
  attempts:number;progress?:{stage:string|null}};
type Snapshot = {rules:Rule[];runs:Run[];publishing_enabled:boolean;defaults:{timezone:string;mode:string;retries:number};profiles:{id:string;platform:string;name:string}[]};
const platforms:Record<string,string> = {linkedin:"LinkedIn",facebook:"Facebook",instagram:"Instagram",x:"X (Twitter)"};
const days = ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"];
const display = (value:string, timezone?:string) => new Date(value).toLocaleString(undefined,{timeZone:timezone});

function useAutomation() {
  const [state,setState]=useState<Snapshot|null>(null);
  const [error,setError]=useState("");
  async function refresh() {
    setState(await request<Snapshot>("/automation"));
    setError("");
  }
  useEffect(()=>{
    const controller=new AbortController();
    let socket:WebSocket|undefined;
    let retry:number|undefined;
    function connect(){
      void request<Snapshot>("/automation",{signal:controller.signal}).then(data=>{
        if(!controller.signal.aborted){setState(data);setError("");}
      }).catch(failure=>{if(!controller.signal.aborted)setError(errorText(failure));});
      socket=new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/api/v1/automation/live");
      socket.onmessage=event=>{if(!controller.signal.aborted){setState(JSON.parse(event.data));setError("");}};
      socket.onclose=()=>{if(!controller.signal.aborted)retry=window.setTimeout(connect,5000);};
    }
    connect();
    return()=>{controller.abort();window.clearTimeout(retry);socket?.close();};
  },[]);
  return {state,error,setError,refresh};
}

export type HistoryRemoval =
  | {kind:"all"}
  | {kind:"run"; run_id:string}
  | {kind:"delivery"; post_id:string; account_id:string};

export function AutomationPanel({view, onRemove}:{
  view:"rules"|"history"|"calendar"|"settings";
  onRemove?:(request:HistoryRemoval)=>void;
}){
  const {state,error,setError,refresh}=useAutomation();
  const [editing,setEditing]=useState<Rule|"new"|null>(null);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  const [history,setHistory]=useState<{events:{id:string;at:string;status:string;detail:string|null}[]}|null>(null);
  const [revision,setRevision]=useState<string|null>(null);
  const [feedback,setFeedback]=useState("");
  const [platform,setPlatform]=useState("linkedin");
  const [frequency,setFrequency]=useState("daily");
  const current=editing && editing!=="new"?editing.config:null;

  async function act(operation:()=>Promise<unknown>, confirmation:string){
    setBusy(true);setMessage("");setError("");
    try{await operation();await refresh();setMessage(confirmation);}catch(failure){setError(errorText(failure));}
    finally{setBusy(false);}
  }

  function edit(rule:Rule|"new"){
    setPlatform(rule==="new"?"linkedin":rule.config.platform);
    setFrequency(rule==="new"?"daily":rule.config.frequency);
    setEditing(rule);
  }

  async function save(event:FormEvent<HTMLFormElement>){
    event.preventDefault();
    const data=new FormData(event.currentTarget);
    const text=(name:string)=>String(data.get(name)??"");
    const body={
      name:text("name"),description:text("description"),goal:text("goal"),platform,account_id:text("profile"),
      content_type:text("tone"),content_format:text("content_format"),count:Number(text("count")),frequency,weekdays:frequency==="weekly"?data.getAll("weekday").map(Number):[0],
      month_day:Number(text("month_day")||1),interval_days:Number(text("interval_days")||2),timezone:text("timezone"),
      start_time:text("start_time"),publish_time:text("publish_time")||null,mode:text("mode"),
      images:data.has("images"),memory:data.has("memory"),analytics:data.has("analytics"),missed:text("missed"),retries:Number(text("retries")),
    };
    await act(async()=>{
      await send(editing==="new"?"/automation/rules":"/automation/rules/"+editing?.id,body,editing==="new"?"POST":"PUT");
      setEditing(null);
    },"Automation rule saved.");
  }

  const active=state?.rules.filter(rule=>rule.enabled)??[];
  const ruleNames=new Map(state?.rules.map(rule=>[rule.id,rule])??[]);
  const upcoming=[...active].filter(rule=>rule.next_at).sort((a,b)=>a.next_at!.localeCompare(b.next_at!));
  const alerts=state?.runs.filter(run=>["waiting_for_approval","failed"].includes(run.status))??[];
  const running=state?.runs.filter(run=>run.status==="running")??[];
  if(view==="calendar" && !upcoming.length) return null;

  return <section className="dash-panel automation-panel" aria-label="Automation">
    <h2>{view==="calendar"?"Upcoming automation runs":view==="settings"?"Automatic publishing":view==="history"?"Execution history":"Automation"}</h2>
    {message && <p role="status">{message}</p>}{error && <p role="alert">{error}</p>}
    {view==="settings" && state && <>
      <p>Automatic publishing is {state.publishing_enabled?"enabled":"disabled"} for this workspace.</p>
      <button className={state.publishing_enabled?"calendar-outline":"dash-primary"} disabled={busy} onClick={()=>{
        const enable=!state.publishing_enabled;
        if(enable && !window.confirm("Authorize scheduled, approved posts to publish through connected accounts?"))return;
        void act(()=>send("/automation/publishing",{enabled:enable},"PUT"),enable?"Publishing authorized.":"Emergency stop enabled. New publishing requests are blocked.");
      }}>{state.publishing_enabled?"Emergency stop publishing":"Authorize automatic publishing"}</button>
      <form className="dash-form" onSubmit={event=>{
        event.preventDefault();
        const fields=new FormData(event.currentTarget);
        void act(()=>send("/automation/defaults",{mode:fields.get("default_mode"),
          timezone:String(fields.get("default_timezone")),retries:Number(fields.get("default_retries"))},"PUT"),"Defaults saved.");
      }}>
        <div className="automation-fields">
          <label>Default mode<select name="default_mode" defaultValue={state.defaults.mode}>
            <option value="manual">Manual approval</option><option value="automatic">Fully automatic</option>
          </select></label>
          <label>Default timezone<input name="default_timezone" defaultValue={state.defaults.timezone} required/></label>
          <label>Default retry limit<input name="default_retries" type="number" min="0" max="4" defaultValue={state.defaults.retries}/></label>
        </div>
        <button className="dash-primary" disabled={busy}>Save automation defaults</button>
      </form>
    </>}
    {view==="history" && state && <div className="history-toolbar">
      <p>{active.length} active · {running.length} running · {alerts.length} need attention</p>
      <button className="history-delete" onClick={()=>onRemove?.({kind:"all"})}>Clear history</button>
    </div>}
    {(view==="history"||view==="calendar") && upcoming.length>0 && <ul>{upcoming.slice(0,5).map(rule=><li key={rule.id}>
      {rule.config.name} · <time dateTime={rule.next_at!}>{display(rule.next_at!,rule.config.timezone)}</time> · {rule.config.timezone}
    </li>)}</ul>}
    {view==="rules" && <>
      <button className="dash-primary" onClick={()=>edit("new")}>New automation rule</button>
      {editing && <form className="dash-form" key={editing==="new"?"new":editing.id} onSubmit={save}>
        <label>Name<input name="name" defaultValue={current?.name} maxLength={100} required/></label>
        <label>Goal or topics<textarea name="goal" defaultValue={current?.goal} minLength={3} maxLength={500} required/></label>
        <label>Instructions<textarea name="description" defaultValue={current?.description} maxLength={350}/></label>
        <div className="automation-fields">
          <label>Platform<select value={platform} onChange={event=>setPlatform(event.target.value)}>{Object.entries(platforms).map(([key,name])=><option key={key} value={key}>{name}</option>)}</select></label>
          <label>Workspace profile<select key={platform} name="profile" defaultValue={current?.account_id??""} required>
            <option value="">Choose profile</option>{state?.profiles.filter(profile=>profile.platform===platforms[platform]).map(profile=><option key={profile.id} value={profile.id}>{profile.name}</option>)}
          </select></label>
          <label>Frequency<select value={frequency} onChange={event=>setFrequency(event.target.value)}>
            {["daily","weekly","monthly","custom"].map(item=><option key={item}>{item}</option>)}
          </select></label>
          <label>Timezone<input name="timezone" defaultValue={current?.timezone??state?.defaults.timezone??"Asia/Karachi"} required/></label>
          <label>Start time<input type="time" name="start_time" defaultValue={current?.start_time??"08:00"} required/></label>
          <label>Preferred publishing time<input type="time" name="publish_time" defaultValue={current?.publish_time??""}/></label>
          {frequency==="weekly"&&<fieldset><legend>Weekdays</legend>{days.map((day,i)=><label key={day}><input type="checkbox" name="weekday" value={i} defaultChecked={current?.weekdays.includes(i)??i===0}/>{day}</label>)}</fieldset>}
          {frequency==="monthly"&&<label>Day of month<input type="number" name="month_day" min="1" max="31" defaultValue={current?.month_day??1}/></label>}
          {frequency==="custom"&&<label>Run every (days)<input type="number" name="interval_days" min="1" max="90" defaultValue={current?.interval_days??2}/></label>}
          <label>Mode<select name="mode" defaultValue={current?.mode??state?.defaults.mode??"manual"}><option value="manual">Manual approval</option><option value="automatic">Fully automatic</option></select></label>
          <label>Tone<select name="tone" defaultValue={current?.content_type??"professional"}>{["professional","educational","conversational"].map(item=><option key={item}>{item}</option>)}</select></label>
          <label>Content format<select name="content_format" defaultValue={current?.content_format??"post"}>
            <option value="post">Post</option><option value="caption">Caption</option>
          </select></label>
          <label>Posts per run<input type="number" name="count" min="1" max="3" defaultValue={current?.count??1} required/></label>
          <label>Retry limit<input type="number" name="retries" min="0" max="4" defaultValue={current?.retries??state?.defaults.retries??2}/></label>
          <label>Missed occurrence<select name="missed" defaultValue={current?.missed??"skip"}><option value="skip">Skip</option><option value="catch_up">Run once when available</option></select></label>
        </div>
        <fieldset><legend>Optional steps</legend>
          <label><input type="checkbox" name="images" defaultChecked={current?.images??true}/>Retrieve images</label>
          <label><input type="checkbox" name="memory" defaultChecked={current?.memory??true}/>Suggest memories</label>
          <label><input type="checkbox" name="analytics" defaultChecked={current?.analytics??true}/>Collect publishing analytics</label>
        </fieldset>
        <div className="dash-modal__buttons"><button type="button" className="dash-text-button" onClick={()=>setEditing(null)}>Cancel edit</button>
        <button className="dash-primary" disabled={busy}>Save rule</button></div>
      </form>}
      <ul>{state?.rules.map(rule=><li key={rule.id}><strong>{rule.config.name}</strong> · {rule.config.frequency} · {rule.enabled?"Active":"Paused"}
        {rule.next_at&&<p>Next run {display(rule.next_at,rule.config.timezone)}</p>}
        <div className="dash-modal__buttons">
          <button className="dash-text-button" onClick={()=>edit(rule)}>Edit</button>
          <button className="dash-text-button" disabled={busy} onClick={()=>void act(()=>send("/automation/rules/"+rule.id+(rule.enabled?"/pause":"/activate")),"Rule updated.")}>{rule.enabled?"Pause":"Activate"}</button>
          <button className="dash-text-button" disabled={busy||!rule.enabled} onClick={()=>void act(()=>send("/automation/rules/"+rule.id+"/trigger"),"Run queued.")}>Run now</button>
          <button className="dash-text-button" disabled={busy} onClick={()=>void act(()=>send("/automation/rules/"+rule.id,undefined,"DELETE"),"Rule archived.")}>Archive</button>
        </div>
      </li>)}</ul>
    </>}
    {view==="history" && state && !state.runs.length && <p>No runs in history.</p>}
    {view==="history" && <ul>{state?.runs.map(run=><li key={run.id}>
      <strong>{ruleNames.get(run.rule_id)?.config.name??"Automation"}</strong> · {run.status.replaceAll("_"," ")}
      {run.progress?.stage&&<> · {run.progress.stage}</>}
      {run.error&&<p>{run.error}</p>}
      <p><time dateTime={run.due_at}>{display(run.due_at,ruleNames.get(run.rule_id)?.config.timezone)}</time></p>
      <div className="dash-modal__buttons">
        <button className="dash-text-button" onClick={()=>void act(async()=>setHistory(await request("/automation/runs/"+run.id)),"Activity loaded.")}>Activity</button>
        {["pending","running","waiting_for_approval"].includes(run.status)&&<button className="dash-text-button" disabled={busy} onClick={()=>void act(()=>send("/automation/runs/"+run.id+"/cancel",{}),"Run cancelled.")}>Cancel run</button>}
        {run.status==="waiting_for_approval"&&<><a href="/dashboard/studio">Review drafts</a>
          <button className="dash-text-button" onClick={()=>void act(()=>send("/automation/runs/"+run.id+"/reject",{}),"Draft rejected.")}>Reject</button>
          <button className="dash-text-button" onClick={()=>{setRevision(run.id);setFeedback("");}}>Request revision</button>
        </>}
        {run.status==="failed"&&<button className="dash-text-button" disabled={busy} onClick={()=>void act(()=>send("/automation/runs/"+run.id+"/retry",{}),"Retry queued.")}>Retry</button>}
        {["completed","cancelled","failed"].includes(run.status) && <button className="history-delete"
          aria-label={"Delete run from " + display(run.due_at)} disabled={busy}
          onClick={()=>onRemove?.({kind:"run",run_id:run.id})}>Delete</button>}
      </div>
    </li>)}</ul>}
    {revision&&<form className="dash-form" onSubmit={event=>{event.preventDefault();void act(async()=>{
        await send("/automation/runs/"+revision+"/revise",{feedback});setRevision(null);
      },"Revision queued for manual approval.");}}>
      <label>Revision instructions<textarea value={feedback} onChange={event=>setFeedback(event.target.value)} maxLength={350} required/></label>
      <button className="dash-primary" disabled={busy}>Queue revision</button>
    </form>}
    {history&&<div><h3>Run activity</h3><button className="dash-text-button" onClick={()=>setHistory(null)}>Close activity</button>
      <ul>{history.events.map(event=><li key={event.id}>{display(event.at)} · {event.status}{event.detail&&" · "+event.detail}</li>)}</ul></div>}
  </section>;
}
