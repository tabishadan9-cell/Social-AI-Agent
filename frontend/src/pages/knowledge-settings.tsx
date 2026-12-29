import { useEffect, useState, type FormEvent } from "react";
import { errorText, request, send } from "@/services/api";

type Item = {id:string; title:string; category:string; kind:string; revision:number; text?:string; source?:string; relationship?:string};
type Suggestion = {title:string;text:string;category:string;importance:number};
type Proposal = {workflow_id:string;key:string;payload:Suggestion};
type Match = {id:string; title:string; text:string; category:string; position:number; source?:string};
const categories = ["profile","experience","skills","projects","achievements","writing","brand","preferences","feedback","research","workflow","performance"];

export function KnowledgeSettings(){
  const [items,setItems] = useState<Item[]>([]);
  const [query,setQuery] = useState("");
  const [matches,setMatches] = useState<Match[]|null>(null);
  const [selected,setSelected] = useState<Item|null>(null);
  const [mode,setMode] = useState("memory");
  const [busy,setBusy] = useState(false);
  const [message,setMessage] = useState("");
  const [problem,setProblem] = useState("");
  const [open,setOpen] = useState(false);
  const [suggestions,setSuggestions] = useState<Suggestion[]>([]);
  const [workflowProposals,setWorkflowProposals] = useState<Proposal[]>([]);
  const [proposal,setProposal] = useState<Proposal|null>(null);
  const [conflicts,setConflicts] = useState<Item[]>([]);
  const [keepBoth,setKeepBoth] = useState(false);
  const [proposed,setProposed] = useState<Suggestion|null>(null);
  async function refresh(){
    const [entries,recent] = await Promise.all([request<Item[]>("/knowledge"),request<Proposal[]>("/knowledge/workflow-proposals")]);
    setItems(entries);
    setWorkflowProposals(recent);
  }
  useEffect(()=>{
    if (!open) return;
    void refresh().catch(error=>setProblem(errorText(error)));
  },[open]);

  async function execute(action:()=>Promise<void>){
    setBusy(true);
    setProblem("");
    setMessage("");
    try {await action();}
    catch(error){setProblem(errorText(error));}
    finally{setBusy(false);}
  }

  async function save(event:FormEvent<HTMLFormElement>){
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const category = String(data.get("category"));
    const title = String(data.get("title") ?? "").trim();
    const text = String(data.get("text") ?? "").trim();
    const days = Number(data.get("days")) || undefined;
    await execute(async()=>{
      if (!keepBoth && ((selected && ["memory","feedback"].includes(selected.kind)) || (!selected && ["memory","feedback"].includes(mode)))) {
        const related = await send<Item[]>("/knowledge/conflicts",{title,text,category:mode==="feedback"?"feedback":category});
        const others = related.filter(item=>item.id!==selected?.id);
        if (others.length) {
          setConflicts(others);
          setMessage("Review related memories before saving.");
          return;
        }
      }
      if (selected) {
        await send("/knowledge/"+selected.id,{title,text,category,revision:selected.revision,retention_days:days,allow_related:keepBoth},"PUT");
      } else if (mode==="document") {
        const file = data.get("file");
        if (!(file instanceof File) || !file.size) throw new Error("Choose a document.");
        await request("/knowledge/upload?"+new URLSearchParams({filename:file.name,category}),{method:"POST",body:file});
      } else if (mode==="website") {
        await send("/knowledge/website",{url:String(data.get("site")),title,category});
      } else {
        await send("/knowledge/"+mode,{title,text,category,retention_days:days,allow_related:keepBoth});
      }
      if (proposal) await send("/knowledge/workflow-proposals/"+proposal.workflow_id+"/"+encodeURIComponent(proposal.key)+"/dismiss");
      await refresh();
      setProposal(null);setConflicts([]);setKeepBoth(false);
      setSelected(null);
      setProposed(null);
      setSuggestions([]);
      form.reset();
      setMatches(null);
      setMessage("Knowledge indexed.");
    });
  }

  async function remove(item:Item){
    if (!window.confirm("Delete this knowledge entry and its search index?")) return;
    await execute(async()=>{
      const response = await fetch("/api/v1/knowledge/"+item.id,{method:"DELETE"});
      if (!response.ok) throw new Error("The entry could not be deleted.");
      setSelected(null);
      setMatches(null);
      await refresh();
      setMessage("Knowledge entry deleted.");
    });
  }

  return <details className="dash-panel calendar-plan-view" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>Knowledge &amp; Memory</summary>
    {open && <>
      {problem && <p role="alert">{problem}</p>}
      {message && <p role="status">{message}</p>}
      <form className="dash-form" onSubmit={event=>{
        event.preventDefault();
        void execute(async()=>{
          const result = await request<{matches:Match[];semantic_available:boolean}>(
            "/knowledge/search?"+new URLSearchParams({q:query.trim()}));
          setMatches(result.matches);
          if (!result.semantic_available) setMessage("Keyword results are available. Semantic search needs the local model.");
        });
      }}>
        <label>Search workspace knowledge<input value={query} onChange={event=>setQuery(event.target.value)} required/></label>
        <button className="calendar-outline" disabled={busy || !query.trim()}>Search</button>
      </form>
      {matches!==null && <ul>{matches.length?matches.map(match=><li key={match.id+":"+match.position}>
        <strong>{match.title}</strong> · {match.category} · section {match.position+1}
        <p>{match.text}</p>{match.source && <a href={match.source} target="_blank" rel="noreferrer">Open source</a>}
      </li>):<li>No relevant knowledge found.</li>}</ul>}
      {workflowProposals.length>0 && <section>
        <h3>Workflow memory suggestions</h3>
        <ul>{workflowProposals.map(item=><li key={item.workflow_id+item.key}>
          <strong>{item.payload.title}</strong><p>{item.payload.text}</p>
          <button type="button" className="dash-text-button" onClick={()=>{
            setSelected(null);setMode("memory");setProposed(item.payload);setProposal(item);setKeepBoth(false);
          }}>Review suggestion</button>
          <button type="button" className="dash-text-button" onClick={()=>void execute(async()=>{
            await send("/knowledge/workflow-proposals/"+item.workflow_id+"/"+encodeURIComponent(item.key)+"/dismiss");await refresh();
          })}>Dismiss suggestion</button>
        </li>)}</ul>
      </section>}
      <form key={selected?.id ?? proposed?.title ?? mode} className="dash-form" onSubmit={save}>
        {!selected && <label>Add knowledge<select value={mode} onChange={event=>{setMode(event.target.value);setProposed(null);setSuggestions([]);}}>
          <option value="memory">Personal or professional note</option><option value="feedback">Feedback for future workflows</option>
          <option value="document">Upload a document</option><option value="website">Import a public website</option>
        </select></label>}
        {(selected || mode!=="document") && <label>Title<input name="title" defaultValue={selected?.title ?? proposed?.title} maxLength={200} required/></label>}
        <label>Category<select name="category" defaultValue={selected?.category ?? proposed?.category ?? "experience"}>
          {categories.map(category=><option key={category} value={category}>{category}</option>)}
        </select></label>
        {selected || mode==="memory" || mode==="feedback" ? <>
          <label>Content<textarea name="text" defaultValue={selected?.text ?? proposed?.text} maxLength={100000} rows={4} required/></label>
          <label>Retention in days (optional)<input type="number" name="days" min="1" max="3650"/></label>
        </> : mode==="website" ? <label>Public page URL<input type="url" name="site" required/></label>
          : <label>Document<input type="file" name="file" accept=".pdf,.docx,.txt,.md,.markdown" required/></label>}
        {!selected && (mode==="memory" || mode==="feedback") && <button type="button" className="dash-text-button" disabled={busy}
          onClick={event=>{
            const form = event.currentTarget.form;
            const text = form ? String(new FormData(form).get("text") ?? "").trim() : "";
            if (!text) {setProblem("Enter text to suggest a memory.");return;}
            void execute(async()=>{
              const result = await send<{suggestions:Suggestion[]}>("/knowledge/suggest",{text});
              setSuggestions(result.suggestions);
              setMessage(result.suggestions.length ? "Choose a suggestion to review before saving." : "No memory was suggested.");
            });
          }}>Suggest memories from text</button>}
        {suggestions.length>0 && !selected && <ul>{suggestions.map(item=><li key={item.title+item.text}>
          <button className="dash-text-button" type="button" onClick={()=>{setProposed(item);setMode("memory");setSuggestions([]);}}>{item.title}</button>
          <p>{item.text}</p>
        </li>)}</ul>}
        {conflicts.length>0 && <fieldset><legend>Related memories to review</legend>
          <ul>{conflicts.map(item=><li key={item.id}><strong>{item.title}</strong> · {item.relationship==="conflict"?"Conflicting preference":"Related memory"}<p>{item.text}</p>
            <button type="button" className="dash-text-button" onClick={event=>{
              const form = event.currentTarget.form;
              const fields = form ? new FormData(form) : null;
              setSelected({...item,text:String(fields?.get("text") ?? ""),title:String(fields?.get("title") ?? item.title)});
              setConflicts([]);setKeepBoth(false);
            }}>Replace this memory</button>
          </li>)}</ul>
          <label><input type="checkbox" checked={keepBoth} onChange={event=>setKeepBoth(event.target.checked)}/>Keep both memories</label>
        </fieldset>}
        <div className="dash-modal__buttons">
          {selected && <button type="button" className="dash-text-button" onClick={()=>setSelected(null)}>Cancel edit</button>}
          <button className="dash-primary" disabled={busy}>{selected?"Save changes":"Add to knowledge"}</button>
        </div>
      </form>
      <h3>Saved entries</h3>
      <ul>{items.length?items.map(item=><li key={item.id}><strong>{item.title}</strong> · {item.category}
        <div className="dash-modal__buttons">
          <button className="dash-text-button" disabled={busy} onClick={()=>void execute(async()=>setSelected(await request<Item>("/knowledge/"+item.id)))}>View or edit</button>
          <button className="dash-text-button" disabled={busy} onClick={()=>void execute(async()=>{
            await send("/knowledge/"+item.id+"/reindex");await refresh();setMessage("Search index rebuilt.");
          })}>Reindex</button>
          <button className="dash-text-button" disabled={busy} onClick={()=>void remove(item)}>Delete</button>
        </div></li>):<li>No saved entries.</li>}</ul>
    </>}
  </details>;
}
