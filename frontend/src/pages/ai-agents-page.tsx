import { activeRun, errorText, platformSlug, request, send, startRun, type Brief, type Run } from "@/services/api";
import { writingTones } from "@/store/settings-data";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Activity, ArrowRight, ImageIcon, Bot, CalendarDays, Check, ChevronRight, Circle, Clock3, Layers, Pause, Pencil, Play, Search, ShieldCheck, Sparkles, Square, UserRound, X } from "lucide-react";
import robot from "@/assets/dashboard-robot.png";
import referenceRobot from "@/assets/agents-reference-robot.png";
import { platforms, type Post } from "@/store/dashboard-data";
import "./ai-agents-page.css";

const agents = [
  { id:"supervisor", name:"Supervisor", icon:Layers, color:"#ae85ff", description:"Organizes the run and passes the brief to enabled specialists." },
  { id:"research", name:"Research", icon:Search, color:"#59b6ff", description:"Suggests angles and keywords based on the brief." },
  { id:"writer", name:"Writer", icon:Pencil, color:"#ba7aff", description:"Turns the brief into a draft for the selected platform." },
  { id:"review", name:"Review", icon:ShieldCheck, color:"#78bfff", description:"Checks the draft for a clear takeaway and a call to action." },
  { id:"scheduling", name:"Scheduling", icon:CalendarDays, color:"#ffb681", description:"Chooses a publishing slot for approved content using Calendar availability and preferences." },
  { id:"analytics", name:"Analytics", icon:Activity, color:"#5cdeef", description:"Reports on verified publications and generates evidence-based recommendations." },
  { id:"images", name:"Image Retrieval", icon:ImageIcon, color:"#44e0c9", description:"Finds relevant photos and diagrams for drafts and records their sources." },
] as const;
const flowOrder = ["research", "analytics", "writer", "images", "review", "scheduling"];
const workflowAgents = flowOrder.map(id=>agents.find(agent=>agent.id===id)!);
type Agent = typeof agents[number];
type AgentId = Agent["id"];
const defaults:Record<string,boolean> = {supervisor:true,research:true,writer:true,review:true,scheduling:false,images:false,analytics:false};

function AgentDialog({ title, close, children }: { title:string; close:()=>void; children:ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="dash-modal agent-dialog" aria-label={title} onClose={close}>
    <header><h2>{title}</h2><button className="dash-icon-button" onClick={close} aria-label="Close dialog"><X/></button></header>{children}
  </dialog>;
}

function AgentSwitch({ label, checked, disabled, change }: { label:string; checked:boolean; disabled?:boolean; change:()=>void }) {
  return <button className="agent-switch" role="switch" aria-checked={checked} aria-label={label} disabled={disabled} onClick={change}><span/></button>;
}

export function AiAgentsPage({ auto, paused, defaultTone, toggleAuto, humanApproval, toggleHumanApproval, posts, refreshWorkspace, savedAgents, saveAgents, openStudio, openComposer, notify }: {
  auto:boolean; paused:boolean; defaultTone:typeof writingTones[number]; toggleAuto:()=>void; humanApproval:boolean; toggleHumanApproval:()=>void; posts:Post[];
  refreshWorkspace:()=>Promise<unknown>; savedAgents:Record<string,boolean>|null; saveAgents:(value:Record<string,boolean>)=>Promise<void>;
  openStudio:()=>void; openComposer:(post:Post)=>void; notify:(message:string)=>void;
}) {
  const settings:{enabled:Record<string,boolean>}={enabled:{...defaults,...savedAgents}};
  const [latest,setLatest]=useState<Run|null>(null);
  const [savedDraftRun,setSavedDraftRun]=useState<Run|null>(null);
  const [dialog,setDialog]=useState<"brief"|"result"|AgentId|null>(null);
  const [error,setError]=useState("");
  const [connectionError,setConnectionError]=useState("");
  const [busy,setBusy]=useState(false);
  const [loaded,setLoaded]=useState(false);
  const run=activeRun(latest)?latest:null;
  const result=latest&&!run?latest:null;
  const current=latest?.progress.stage;
  const selectedAgent=agents.find(agent=>agent.id===dialog);
  const draft=posts.find(post=>post.workflowId===latest?.id);
  const steps:Brief["stages"]=[];
  if(settings.enabled.research) steps.push("research");
  if(settings.enabled.analytics) steps.push("analytics");
  if(settings.enabled.writer) steps.push("writing");
  if(settings.enabled.writer && settings.enabled.images) steps.push("images");
  if(settings.enabled.writer && settings.enabled.review) steps.push("review");
  if(settings.enabled.writer && settings.enabled.review && settings.enabled.scheduling) steps.push("scheduling");
  const selectedStages = steps.length + (steps.length===1 ? " specialist stage" : " specialist stages");
  const workflowSummary = !settings.enabled.supervisor ? "Supervisor disabled" :
    steps.length ? "Supervisor + " + selectedStages : "Supervisor ready · Enable a specialist";
  const writerDependenciesSkipped = !settings.enabled.writer && (settings.enabled.images || settings.enabled.review);
  const tasks=latest?.progress.tasks ?? [];
  const complete=tasks.filter(task=>task.status==="succeeded").length;
  const progress=tasks.length?Math.round(100*complete/tasks.length):0;

  useEffect(()=>{
    const controller=new AbortController();
    let previous="";
    let timer:number|undefined;
    async function check(){
      try {
        const recent=await request<Run[]>("/workflows",{signal:controller.signal});
        if(controller.signal.aborted)return;
        const next=recent[0]??null;
        setLatest(next);
        setSavedDraftRun(recent.find(item=>item.has_saved_draft && item.brief.platform==="linkedin" &&
          item.status==="failed" && item.progress.tasks.some(task=>task.stage==="images"&&task.status==="failed") &&
          item.progress.tasks.some(task=>task.stage==="research"&&task.status==="succeeded"))??null);
        setLoaded(true);
        setConnectionError("");
        if(next&&!activeRun(next)&&previous!==next.id+next.status){
          previous=next.id+next.status;
          await refreshWorkspace();
        }
      }catch(failure){if(!controller.signal.aborted){setLoaded(true);setConnectionError(errorText(failure));}}
      if(!controller.signal.aborted)timer=window.setTimeout(check,4000);
    }
    void check();
    return()=>{controller.abort();window.clearTimeout(timer);};
  },[refreshWorkspace]);

  const activeRunId=run?.id;
  useEffect(()=>{
    if(!activeRunId)return;
    const controller=new AbortController();
    const events=new EventSource("/api/v1/workflows/"+encodeURIComponent(activeRunId)+"/events");
    let pending:AbortController|undefined;
    events.addEventListener("progress",()=>{
      pending?.abort();
      const refresh=new AbortController();
      pending=refresh;
      void request<Run>("/workflows/"+activeRunId,{signal:refresh.signal}).then(next=>{
        if(!controller.signal.aborted && !refresh.signal.aborted)
          setLatest(current=>current?.id===next.id?next:current);
        if(!activeRun(next))events.close();
      }).catch(()=>{});
    });
    return()=>{controller.abort();pending?.abort();events.close();};
  },[activeRunId]);

  async function start(event:FormEvent<HTMLFormElement>){
    event.preventDefault();
    if(busy)return;
    const fields=new FormData(event.currentTarget);
    const goal=String(fields.get("topic")).trim();
    const tone=String(fields.get("tone")).toLowerCase();
    if(!settings.enabled.supervisor||goal.length<3||!steps.length){setError("Enter a topic and enable a specialist.");return;}
    setBusy(true);
    try{
      const next=await startRun({
        goal,stages:steps,platform:platformSlug(String(fields.get("platform"))),
        writing:{tone:tone==="conversational"?"conversational":tone==="professional"?"professional":"educational"},
      },auto);
      setLatest(next);
      setError("");
      setDialog(null);
    }catch(failure){setError(errorText(failure));}
    finally{setBusy(false);}
  }

  async function runSavedDraft(sourceId:string){
    if(busy)return;
    setBusy(true);
    setError("");
    try{
      setLatest(await send<Run>("/workflows/"+sourceId+"/review-saved-draft"));
      setDialog(null);
    }catch(failure){setError(errorText(failure));}
    finally{setBusy(false);}
  }

  async function control(action:"auto"|"pause"|"step"|"cancel"){
    if(!run||busy)return;
    setBusy(true);
    try{await send("/workflows/"+run.id+"/control/"+action);setLatest({...run,control:action});}
    catch(failure){notify(errorText(failure));}
    finally{setBusy(false);}
  }

  function status(id:AgentId){
    if(id==="scheduling" && settings.enabled.scheduling && (!settings.enabled.writer || !settings.enabled.review)) return "Skipped";
    const stage=id==="writer"?"writing":id;
    const task=tasks.find(item=>item.stage===stage);
    if(current===stage&&run)return run.status==="waiting"?"Paused":"Running";
    if(task)return task.status==="succeeded"?"Complete":task.status==="failed"?"Failed":task.status==="blocked"?"Blocked":"Queued";
    if (!settings.enabled[id]) return "Disabled";
    if ((id==="images" || id==="review") && !settings.enabled.writer) return "Skipped";
    return "Ready";
  }

  function output(agent:AgentId){
    const stage=agent==="writer"?"writing":agent;
    return result?.result?.tasks.find(task=>task.stage===stage)?.detail ?? "";
  }

  return <div className="agents-page">
    <section className="agent-roster agent-panel" aria-label="Agent roster">
      <div className="agent-scene" aria-hidden="true"><img src={referenceRobot} alt=""/></div>
      <div className="agent-cards">{agents.map(agent => <article key={agent.id} style={{ "--agent-accent":agent.color } as React.CSSProperties} className="agent-card">
        <button className="agent-card-detail" onClick={() => setDialog(agent.id)} aria-label={agent.name + " Agent details"}><span className="agent-icon"><agent.icon/></span><span><strong>{agent.name} Agent</strong><small data-disabled={!settings.enabled[agent.id]}>{settings.enabled[agent.id]?"Enabled":"Disabled"}</small></span></button>
        <AgentSwitch label={agent.name + " Agent"} checked={settings.enabled[agent.id]} disabled={Boolean(run)} change={() => void saveAgents({...settings.enabled,[agent.id]:!settings.enabled[agent.id]}).catch(failure=>notify(errorText(failure)))}/>
      </article>)}</div>
    </section>
    <div className="agent-dashboard">
      <section className="agent-workflow agent-panel" aria-labelledby="agent-workflow-title">
        <header><h2 id="agent-workflow-title"><Layers/> Workflow</h2><span>{run ? run.status==="waiting" ? "Waiting for next step" : "Running" : auto ? "Autonomous mode" : "Manual mode"}</span></header>
        <div className="agent-flow-supervisor"><div className="agent-flow-step"><button style={{ "--agent-accent":agents[0].color } as React.CSSProperties} className="agent-icon" aria-label="Supervisor workflow details" title={"Supervisor · " + status("supervisor")} data-status={status("supervisor")} onClick={() => setDialog("supervisor")}><Layers/></button><span>Supervisor</span></div></div>
        <div className="agent-flow">
          <div className="agent-flow-step"><button className="agent-icon agent-play" title={run ? "Advance workflow" : "Run workflow"} aria-label={run ? "Advance workflow" : "Run workflow"} disabled={!loaded||busy||paused||(run ? run.status!=="waiting" : !settings.enabled.supervisor||!steps.length)} onClick={() => { if (run) void control("step"); else { setError(""); setDialog("brief"); } }}><Play/></button><span>{run ? "Advance" : "Start"}</span></div>
          {workflowAgents.map(agent => <div key={agent.id} className="agent-flow-step"><button className="agent-icon" style={{ "--agent-accent":agent.color } as React.CSSProperties} title={agent.name + " · " + status(agent.id)} aria-label={agent.name + " workflow details"} data-status={status(agent.id)} onClick={() => setDialog(agent.id)}><agent.icon/></button><span>{agent.name}</span></div>)}
          <div className="agent-flow-step"><span className="agent-icon agent-finish" aria-hidden="true"><Check/></span><span>Output</span></div>
        </div>
        <div className="agent-workflow-footer">
          <span>{run ? run.brief.goal : paused ? "Automation paused in Settings" : settings.enabled.supervisor ? "Set a topic to start a workflow" : "Enable the Supervisor Agent to start a workflow"}</span>
          {run && <div className="agent-run-controls">{auto && <button disabled={busy||paused} onClick={() => void control(run.control==="pause"?"auto":"pause")}>{run.control==="pause" ? <Play/> : <Pause/>}{run.control==="pause" ? "Resume" : "Pause after step"}</button>}<button disabled={busy||run.control==="cancel"} onClick={() => void control("cancel")}><Square/> {run.control==="cancel"?"Canceling…":"Cancel run"}</button></div>}
        </div>
      </section>
      <section className="agent-modes agent-panel" aria-label="Workflow settings">
        <div><Bot/><span>Autonomous Mode<small>Advance steps automatically</small></span><AgentSwitch label="Autonomous Mode" checked={auto} disabled={paused} change={toggleAuto}/></div>
        <div><UserRound/><span>Human Approval<small>Require your approval after automated review</small></span><AgentSwitch label="Require human approval" checked={humanApproval} change={toggleHumanApproval}/></div>
      </section>
      <section className="agent-health agent-panel" aria-labelledby="agent-health-title">
        <div className="agent-core" aria-hidden="true"><i/><i/><i/></div>
        <div className="agent-health-copy"><h2 id="agent-health-title">Workflow Progress</h2><progress value={progress} max="100" aria-label="Workflow progress"/><p>{run && !tasks.length ? "Preparing workflow…" : latest ? complete+" of "+tasks.length+" steps complete" : loaded ? workflowSummary : "Loading runs…"}</p>{loaded && !run && writerDependenciesSkipped && <p>Image Retrieval and Review need a draft from the Writer.</p>}{result?.status==="awaiting_approval" && <p>Approve every reviewed draft in <button className="agent-text-button" onClick={openStudio}>Content Studio</button> to continue. <button className="agent-text-button" disabled={busy} onClick={async()=>{setBusy(true);try{await send("/workflows/"+result.id+"/control/cancel");}catch(error){notify(errorText(error));}finally{setBusy(false);}}}>Cancel workflow</button></p>}{(result?.status==="interrupted" || result?.status==="awaiting_approval") && <button className="agent-text-button" disabled={busy||paused} onClick={async()=>{
          setBusy(true);try{setLatest(await send<Run>("/workflows/"+result.id+"/resume?automatic="+auto));}
          catch(error){notify(errorText(error));}finally{setBusy(false);}
        }}>{result.status==="awaiting_approval"?"Continue after approval":"Resume interrupted run"} <Play/></button>}{result && <button className="agent-text-button" onClick={() => {setError("");setDialog("result");}}>View last run <ArrowRight/></button>}</div>
        <div className="agent-signal" aria-hidden="true"><span><img src={robot} alt=""/></span><Activity/></div>
      </section>
      <section className="agent-activity agent-panel" aria-labelledby="agent-activity-title">
        <header><h2 id="agent-activity-title"><Sparkles/> Agent Activity</h2></header>
        <div className="agent-log">{workflowAgents.map(agent => { const state = status(agent.id); return <button key={agent.id} onClick={() => setDialog(agent.id)} style={{ "--agent-accent":agent.color } as React.CSSProperties}><span className="agent-icon"><agent.icon/></span><span>{agent.name}</span><small data-state={state}>{state}</small>{state === "Complete" ? <Check/> : state === "Running" ? <Activity/> : state === "Queued" || state === "Paused" ? <Clock3/> : <Circle/>}</button>; })}</div>
        <p className="agent-announcement" role="status">{connectionError || (run ? "Current step: " + (current??"queued") : result ? "Last run: " + result.status.replaceAll("_"," ") : "No runs yet")}</p>
      </section>
    </div>
    {dialog === "brief" && <AgentDialog title="Run workflow" close={() => setDialog(null)}>
      <form className="dash-form" onSubmit={start} onChange={() => setError("")}>
        <label>Topic<input name="topic" required minLength={3} maxLength={120} defaultValue={result?.brief.goal} placeholder="e.g. A practical guide to AI workflows" autoFocus/></label>
        <label>Platform<select name="platform" defaultValue={platforms[0]}>{platforms.map(platform => <option key={platform}>{platform}</option>)}</select></label>
        <label>Tone<select name="tone" defaultValue={defaultTone}>{writingTones.map(tone => <option key={tone}>{tone}</option>)}</select></label>
        <p>{workflowSummary} · {auto ? "Autonomous mode" : "Manual mode"} · {settings.enabled.review && settings.enabled.writer ? "Automated review enabled" : "No automated review"}</p>
        {error && <p role="alert">{error}</p>}
        <div className="dash-modal__buttons"><button type="button" className="dash-text-button" onClick={() => setDialog(null)}>Cancel</button><button className="dash-primary" type="submit" disabled={busy}><Play/> {busy?"Starting…":"Start run"}</button></div>
      </form>
    </AgentDialog>}
    {selectedAgent && <AgentDialog title={selectedAgent.name + " Agent"} close={() => setDialog(null)}><div className="agent-dialog-content"><p>{selectedAgent.description}</p><p>Status: <strong>{status(selectedAgent.id)}</strong></p>{output(selectedAgent.id) && <p>{output(selectedAgent.id)}</p>}</div></AgentDialog>}
    {dialog === "result" && result && <AgentDialog title="Last workflow run" close={() => setDialog(null)}>
      <div className="agent-dialog-content"><p><strong>{result.brief.goal}</strong> · {result.brief.platform}</p><p>{result.result?.termination_reason ?? result.status}</p><ul>{result.result?.tasks.map(task=><li key={task.stage}><strong>{task.stage}</strong> {task.detail}{task.output?.research && <p>{task.output.research.summary}</p>}{task.output?.research?.gaps?.map(gap=><p key={gap}>{gap}</p>)}{task.output?.unavailable?.map(item=><p key={item.reason}>{item.reason}</p>)}{task.output?.attached?.map(item=><p key={item.source_url}>{item.license==="unverified"?"Image · License unverified":"Verified image"} · {item.author && item.author+" · "}<a href={item.source_url} target="_blank" rel="noreferrer">Image source</a>{item.license_url && <> · <a href={item.license_url} target="_blank" rel="noreferrer">{item.license}</a></>}</p>)}{task.output?.report?.posts.map((review,index)=><div key={index}><p>{review.status.replaceAll("_"," ")} · {review.total}/100 · {review.feedback}</p>{review.issues.map((issue,i)=><p key={i}>{issue.feedback}</p>)}</div>)}</li>)}</ul>
      {draft?.composer?.media?.filter(item=>item.kind==="image").map(item=><img key={item.id} src={"/api/v1/media/"+encodeURIComponent(item.id)} alt={item.name} style={{maxWidth:"100%",maxHeight:280,objectFit:"contain"}}/>)}
      {savedDraftRun && settings.enabled.images && settings.enabled.review && <>
        {result.brief.goal!==savedDraftRun.brief.goal && <p>Saved LinkedIn draft · {savedDraftRun.brief.goal}</p>}
        <button className="dash-primary" disabled={busy||paused} onClick={()=>void runSavedDraft(savedDraftRun.id)}>
          {busy?"Starting…":"Run Image Retrieval and Review"}
        </button>
      </>}
      {error && <p role="alert">{error}</p>}
      {draft && <p>Draft status: <strong>{draft.approval ?? draft.status}</strong></p>}
      {draft && <div className="agent-result-actions"><button className="dash-primary" onClick={openStudio}>Open Content Studio <ChevronRight/></button><button className="dash-text-button" onClick={() => openComposer(draft)}>Open in Create Post</button></div>}</div>
    </AgentDialog>}
  </div>;
}
