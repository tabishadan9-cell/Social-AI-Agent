import { errorText, request, type Brief, type Run, type StudioRemoval, type Workspace } from "@/services/api";
import { writingTones, type Preferences } from "@/store/settings-data";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ArrowRight, BadgeCheck, BarChart3, Check, ChevronDown, Clapperboard, CloudUpload, FileText, Folder, Grid2X2, Image, Layers, Lightbulb, List, Trash2, Play, Plus, RefreshCw, Link2, Sparkles, WandSparkles, X, Zap } from "lucide-react";
import sheet from "@/assets/studio-library.png";
import { addMedia, getMedia } from "@/services/composer-media";
import { platforms, readLocal, type Post } from "@/store/dashboard-data";
import { type StudioAsset } from "@/store/studio-data";
import "./content-studio-page.css";

const tabs = [["Library", Layers], ["AI Writer", WandSparkles], ["Ideas", Lightbulb], ["Drafts", FileText], ["Approvals", BadgeCheck], ["Media", Image]] as const;
type Tab = typeof tabs[number][0];
type Removal = { kind:"remove"; request:StudioRemoval; title:string; message:string };
type DialogState = Removal | { kind:"article" } | { kind:"asset"; asset:StudioAsset } | { kind:"review"; post:Post } | { kind:"generate"; video:boolean };
const ideaIcons = [Lightbulb, BarChart3, Layers, FileText];

function StudioDialog({ title, close, children }: { title:string; close:()=>void; children:ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} aria-label={title} className="dash-modal studio-modal" onClose={close}>
    <header><h2>{title}</h2><button className="dash-icon-button" onClick={close} aria-label="Close dialog"><X size={17}/></button></header>{children}
  </dialog>;
}

function Thumbnail({ asset, controls = false }: { asset:StudioAsset; controls?:boolean }) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    if (asset.artwork !== undefined) return;
    let stillMounted = true;
    let objectUrl = "";
    getMedia(asset.id).then(blob => {
      if (blob && stillMounted) { objectUrl = URL.createObjectURL(blob); setUrl(objectUrl); }
    }).catch(() => {});
    return () => { stillMounted = false; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [asset.id, asset.artwork]);
  if (asset.artwork !== undefined) return <div className="studio-thumbnail" style={{backgroundImage:`url(${sheet})`,backgroundPosition:`${(asset.artwork % 4) * 100 / 3}% ${asset.artwork < 4 ? 0 : 100}%`}} />;
  if (!url) return <div className="studio-thumbnail studio-thumbnail--placeholder"><Image size={24}/></div>;
  return asset.kind === "video" ? <video className="studio-thumbnail" src={url} controls={controls} muted={!controls} preload="metadata"/> : <img className="studio-thumbnail" src={url} alt=""/>;
}

export function ContentStudioPage({ version, remove, posts, upsert, openComposer, notify, search, defaults, assets, saveAssets: persistAssets, generateDraft, approveDraft }: {
  version:number; remove:(request:StudioRemoval)=>Promise<Workspace>;
  posts:Post[]; approveDraft:(id:string)=>Promise<void>; assets:StudioAsset[]; saveAssets:(items:StudioAsset[])=>Promise<void>; generateDraft:(topic:string,platform:string,options?:Brief["writing"],source?:string[])=>Promise<Post>; upsert:(post:Post)=>Promise<void>; openComposer:(post?:Post)=>void; notify:(message:string)=>void; search:string; defaults:Preferences;
}) {
  const [tab, setTab] = useState<Tab>("Library");
  const [kind, setKind] = useState("All Content");
  const [platform, setPlatform] = useState("Platform");
  const [layout, setLayout] = useState<"grid"|"list">("grid");
  const [checked, setChecked] = useState<string[]>([]);
  const [dialog, setDialog] = useState<DialogState|null>(null);
  const [removalError, setRemovalError] = useState("");
  const [newMenu, setNewMenu] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [topic, setTopic] = useState("");
  const [audience, setAudience] = useState("LinkedIn");
  const [tone, setTone] = useState<string>(defaults.writing.tone);
  const [model, setModel] = useState(defaults.model.name==="Concise preview" ? "Concise (Local)" : "Qwen3 1.7B");
  const [ideas,setIdeas]=useState<string[]>([]);
  const [ideasLoading,setIdeasLoading]=useState(true);
  const [ideaRefresh,setIdeaRefresh]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    setIdeasLoading(true);
    request<Run[]>("/workflows",{signal:controller.signal}).then(runs=>{
      if(controller.signal.aborted)return;
      const topics=runs.flatMap(run=>run.result?.tasks.flatMap(task=>task.output?.research?.topics??[])??[]);
      setIdeas([...new Set(topics.map(topic=>topic.title))].slice(0,12));
    }).catch(failure=>{if(!controller.signal.aborted)notify(errorText(failure));})
      .finally(()=>{if(!controller.signal.aborted)setIdeasLoading(false);});
    return()=>controller.abort();
  },[ideaRefresh,notify]);
  const [writing, setWriting] = useState<Post|null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const writer = useRef<HTMLTextAreaElement>(null);
  const drafts = posts.filter(post => post.status === "Draft");
  const approvals = drafts.filter(post => post.approval === "Pending");
  const ideaList=search.trim()?ideas:ideas.slice(0,4);
  const query = search.trim().toLowerCase();
  const visibleAssets = assets.filter(asset => (kind === "All Content" || asset.kind === kind) && (platform === "Platform" || asset.platform === platform) && asset.name.toLowerCase().includes(query));
  const matches = (post:Post) => !query || (post.title + " " + post.body).toLowerCase().includes(query);
  const visiblePosts = drafts.filter(matches);
  const published = posts.filter(post => post.status === "Published" && matches(post));
  const bytes = assets.reduce((total, asset) => total + (asset.size ?? 0), 0);
  const storage = Math.round(bytes / (10 * 1024 ** 3) * 100);
  const amount = bytes >= 1024 ** 3 ? (bytes / 1024 ** 3).toFixed(2) + " GB" : (bytes / 1024 ** 2).toFixed(1) + " MB";

  const selectionKind = tab === "Approvals" ? "approval" : tab === "Drafts" ? "draft" : "media";
  const visibleReviews = selectionKind === "approval" ? approvals.filter(matches) : visiblePosts;
  const selectable = selectionKind === "media" ? visibleAssets : visibleReviews;
  const selected = selectable.filter(item => checked.includes(item.id)).map(item => item.id);
  useEffect(() => { setChecked([]); }, [tab, query, platform, kind]);

  function toggleSelection(id:string) {
    setChecked(current => current.includes(id) ? current.filter(value => value !== id) : [...current, id]);
  }

  const selectionBar = selected.length > 0 && <div className="studio-selection">
    <span role="status">{selected.length} selected</span>
    <button disabled={busy} onClick={()=>confirmRemoval(selectionKind, selected)}>
      {selectionKind === "approval" ? "Withdraw selected" : "Delete selected"}
    </button>
    <button onClick={()=>setChecked([])}>Clear selection</button>
  </div>;

  function confirmRemoval(kind:StudioRemoval["kind"], ids:string[]) {
    const media = assets.filter(item => ids.includes(item.id));
    const affected = kind === "media" ? posts.filter(item => item.composer?.media?.some(asset => ids.includes(asset.id))) :
      posts.filter(item => ids.includes(item.id));
    const count = ids.length;
    const multiple = count > 1;
    const title = kind === "approval" ? (multiple ? `Withdraw ${count} requests` : "Withdraw approval request") :
      kind === "draft" ? (multiple ? `Delete ${count} drafts` : "Delete draft") :
      multiple ? "Delete selected media" : media[0].kind === "image" ? "Delete image" : "Delete video";
    let message = kind === "approval" ?
      (multiple ? `Withdraw ${count} approval requests? The drafts will stay in Drafts.` :
        `Withdraw the request for “${affected[0].title}”? The draft will stay in Drafts.`) :
      kind === "draft" ? (multiple ? `Delete ${count} selected drafts?` : `Delete “${affected[0].title}” from Drafts?`) :
      `Remove ${multiple ? count+" files" : "“"+media[0].name+"”"} from the library?`;
    if (kind === "draft" && affected.some(item => item.approval === "Pending")) {
      message += " This also removes pending approval requests for the selected drafts.";
    }
    if (kind === "media" && affected.some(item => item.status === "Draft")) {
      message += " This will detach the media from drafts and clear their approvals.";
    }
    if (kind === "media" && affected.some(item => item.status !== "Draft")) {
      message += " Scheduled and published posts will keep their copies.";
    }
    if (affected.some(item => item.workflowId && item.approval === "Pending" && item.reviewPassed)) {
      message += " This cancels affected pending workflows and withdraws other requests in the same batches.";
    }
    setRemovalError("");
    setDialog({kind:"remove", request:{kind, ids, version}, title, message});
  }

  async function removeContent(removal:Removal) {
    if (busy) return;
    setBusy(true);
    try {
      const saved = await remove(removal.request);
      setChecked(current => current.filter(id => !removal.request.ids.includes(id)));
      setWriting(current => current ? saved.posts.find(post => post.id === current.id) ?? null : null);
      setDialog(null);
      const count = removal.request.ids.length;
      notify(removal.request.kind === "approval" ? (count > 1 ? `${count} requests withdrawn.` : "Approval request withdrawn.") :
        removal.request.kind === "draft" ? (count > 1 ? `${count} drafts deleted.` : "Draft deleted.") : "Media removed from the library.");
    } catch (error) {
      setRemovalError(errorText(error));
    } finally {
      setBusy(false);
    }
  }

  async function saveAssets(next:StudioAsset[]) {
    try { await persistAssets(next); return true; }
    catch (failure) { notify(errorText(failure)); return false; }
  }

  async function upload(files: FileList | File[]) {
    if (!files.length || busy) return;
    const accepted = [...files].filter(file => /^(image\/(png|jpeg|webp|gif)|video\/(mp4|webm))$/.test(file.type) && file.size <= 100 * 1024 ** 2);
    if (!accepted.length) { notify("Choose an image or video under 100 MB."); return; }
    setBusy(true);
    try {
      const items = await Promise.allSettled(accepted.map(async file => ({ ...await addMedia(file), size:file.size, platform:"LinkedIn" as const })));
      const saved = items.flatMap(result => result.status === "fulfilled" ? [result.value] : []);
      if (saved.length && !await saveAssets([...saved, ...assets])) return;
      notify(saved.length ? `${saved.length} file${saved.length === 1 ? "" : "s"} added to Media.${saved.length < files.length ? " Some files could not be imported." : ""}` : "The browser could not import these files.");
    } finally { setBusy(false); if (picker.current) picker.current.value = ""; }
  }

  function makeDraft(subject:string) {
    const title = subject.trim().replace(/\s+/g, " ").slice(0,120);
    const body="";
    return { id:crypto.randomUUID(), title, body, platform:audience as Post["platform"], date:"", status:"Draft" as const };
  }

  async function generate(event:FormEvent) {
    event.preventDefault();
    if (!topic.trim()||busy) return;
    setBusy(true);
    try {
      const selectedTone=tone==="Professional"?"professional":tone==="Conversational"?"conversational":"educational";
      setWriting(await generateDraft(topic+(model==="Concise (Local)"?"\nKeep the draft concise.":""),audience,{tone:selectedTone}));
    }catch(failure){notify(errorText(failure));}
    finally{setBusy(false);}
  }

  function startIdea(idea:string) { setTopic(idea); setTab("AI Writer"); setWriting(null); }

  function moveAsset(id:string, target:string) {
    if (id === target) return;
    const from = assets.findIndex(asset => asset.id === id);
    const to = assets.findIndex(asset => asset.id === target);
    if (from < 0 || to < 0) return;
    const reordered = [...assets];
    const [asset] = reordered.splice(from, 1);
    reordered.splice(to, 0, asset);
    saveAssets(reordered);
  }

  async function convertArticle(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if(busy)return;
    const fields=new FormData(event.currentTarget);
    const title=String(fields.get("title")).trim();
    const source=String(fields.get("article")).trim();
    if(!title||!source)return;
    setBusy(true);
    try{
      const draft=await generateDraft("Turn this supplied article into an original social post: "+title,audience,undefined,[source]);
      openComposer(draft);
    }catch(failure){notify(errorText(failure));}
    finally{setBusy(false);}
  }

  function useAsset(asset: StudioAsset) {
    const draft = makeDraft(asset.name.replace(/\.[^.]+$/, ""));
    openComposer({ ...draft, platform:asset.platform, composer:{html:"", media:[asset], activeMedia:asset.id, date:"", time:""} });
  }

  const metrics = [
    {label:"Total Assets",value:assets.length, icon:Image, color:"purple"},
    {label:"Images",value:assets.filter(a=>a.kind==="image").length, icon:Image,color:"cyan"},
    {label:"Videos",value:assets.filter(a=>a.kind==="video").length, icon:Play,color:"violet"},
    {label:"Drafts",value:drafts.length, icon:Layers,color:"green"},
  ] as const;
  const library = <section className="dash-panel studio-library">
    <header className="studio-title"><Folder/><h2>{tab === "Media" ? "Media Library" : "Content Library"}</h2><div className="studio-filters">
      <select aria-label="Content type" value={kind} onChange={event=>setKind(event.target.value)}><option>All Content</option><option value="image">Images</option><option value="video">Videos</option></select>
      <select aria-label="Filter by platform" value={platform} onChange={event=>setPlatform(event.target.value)}><option>Platform</option>{platforms.map(item=><option key={item}>{item}</option>)}</select>
      <div className="studio-layout-toggle"><button aria-label="Grid view" aria-pressed={layout==="grid"} onClick={()=>setLayout("grid")}><Grid2X2/></button><button aria-label="List view" aria-pressed={layout==="list"} onClick={()=>setLayout("list")}><List/></button></div>
    </div></header>
    {selectionBar}
    {visibleAssets.length ? <div className={`studio-gallery studio-gallery--${layout}`}>{visibleAssets.map(asset=><article className="studio-tile" key={asset.id} draggable onDragStart={event=>{event.dataTransfer.setData("application/x-socialagent-asset",asset.id);event.dataTransfer.effectAllowed="move";}} onDragOver={event=>{if(event.dataTransfer.types.includes("application/x-socialagent-asset"))event.preventDefault();}} onDrop={event=>{const id=event.dataTransfer.getData("application/x-socialagent-asset");if(id){event.preventDefault();moveAsset(id,asset.id);}}}>
      <button className="studio-tile__open" onClick={()=>setDialog({kind:"asset",asset})}><Thumbnail asset={asset}/><strong>{asset.name}</strong>{asset.kind==="video" && <small><Play size={9}/>{asset.duration ?? "Video"}</small>}</button>
      <button className="studio-delete" title="Delete media" aria-label={`Delete ${asset.name}`} disabled={busy}
        onClick={()=>confirmRemoval("media", [asset.id])}><Trash2 size={16}/></button>
      <input type="checkbox" aria-label={`Select ${asset.name}`} checked={checked.includes(asset.id)} onChange={()=>toggleSelection(asset.id)}/>
    </article>)}</div> : <p className="studio-empty">No assets match these filters.</p>}
  </section>;
  const writerPanel = <section className="dash-panel studio-writer">
    <header className="studio-title"><WandSparkles/><h2>AI Writing Assistant</h2><select aria-label="Writing preset" value={model} onChange={event=>setModel(event.target.value)}><option>Qwen3 1.7B</option><option>Concise (Local)</option></select></header>
    <form onSubmit={generate}>
      <div className="studio-prompt"><textarea ref={writer} aria-label="Post idea" placeholder="Describe your post idea..." maxLength={260} value={topic} onChange={event=>setTopic(event.target.value)} required/><div>
      <select aria-label="Writing platform" value={audience} onChange={event=>setAudience(event.target.value)}>{platforms.map(item=><option key={item}>{item}</option>)}</select>
      <select aria-label="Writing tone" value={tone} onChange={event=>setTone(event.target.value)}>{writingTones.map(toneOption=><option key={toneOption}>{toneOption}</option>)}</select></div></div>
      {(defaults.writing.guidance || defaults.writing.tags.length>0) && <details className="prefs-studio-guidance"><summary>Writing preferences</summary>{defaults.writing.guidance && <p>{defaults.writing.guidance}</p>}{defaults.writing.tags.length>0 && <p>{defaults.writing.tags.join(" · ")}</p>}</details>}
    <div className="studio-writer-actions">
        <button type="button" aria-label="Add an example prompt" onClick={()=>{setTopic(ideas[0]??"Describe a practical lesson for your audience");writer.current?.focus();}}><Image/></button>
        <button type="button" aria-label="Add a video prompt" onClick={()=>{setTopic("Plan a short video about ");writer.current?.focus();}}><Clapperboard/></button>
        <button type="button" aria-label="Add a link prompt" onClick={()=>{setTopic(current=>current+" Include a useful resource link.");writer.current?.focus();}}><Link2/></button>
        <button type="button" aria-label="Add hashtag prompt" onClick={()=>{setTopic(current=>current+" Include relevant hashtags.");writer.current?.focus();}}>#</button>
        <button className="dash-primary" type="submit" disabled={busy}>{busy?"Working…":"Generate"} <Sparkles size={12}/></button>
      </div>
    </form>
    {writing && <div className="studio-writing-result"><strong>{writing.title}</strong><p>{writing.body}</p><button className="dash-primary" onClick={()=>openComposer(writing)}>Open in Create Post</button></div>}
  </section>;
  const ideasPanel = <section className="dash-panel studio-ideas">
    <header className="studio-title"><Lightbulb/><h2>Content Ideas for You</h2><button className="studio-inline" onClick={()=>setIdeaRefresh(current=>current+1)}>Refresh <RefreshCw/></button></header>
    {!ideaList.length&&<p className="studio-empty">{ideasLoading?"Loading research ideas…":"Run Research in AI Agents to collect topics."}</p>}
    {ideaList.filter(idea=>idea.toLowerCase().includes(query)).map((idea,index)=>{const Icon=ideaIcons[index%ideaIcons.length];return <button className="studio-idea" key={idea} onClick={()=>startIdea(idea)}><span><Icon/></span><span>{idea}</span><Plus/></button>;})}
  </section>;
  function reviews(items:Post[], full=false, heading=tab as string) {
    return <section className="dash-panel studio-reviews"><header className="studio-title"><FileText/><h2>{full ? heading : "Drafts & Approvals"}</h2>{!full && <button className="studio-inline" onClick={()=>setTab("Drafts")}>View All <ArrowRight/></button>}</header>
      {full && heading === tab && selectionBar}
      {items.length ? items.map(post => <div className="studio-review-row" key={post.id}>
        {full && post.status === "Draft" && <input type="checkbox" checked={checked.includes(post.id)}
          aria-label={`Select ${tab === "Approvals" ? "approval request for" : "draft"} ${post.title}`}
          onChange={()=>toggleSelection(post.id)}/>}
        <button className="studio-review" onClick={()=>setDialog({kind:"review",post})}>
          <span><FileText/></span><span><strong>{post.title}</strong>
            <small>{post.approval==="Pending" ? "Pending approval" : post.approval==="Approved" ? "Approved" : post.status}</small>
          </span><em data-status={post.approval}>{post.approval ?? post.status}</em>
        </button>
        {post.status==="Draft" && <button className="studio-delete" disabled={busy}
          title={tab==="Approvals" ? "Withdraw request" : "Delete draft"}
          aria-label={`${tab==="Approvals" ? "Withdraw approval request for" : "Delete draft"} ${post.title}`}
          onClick={()=>confirmRemoval(tab==="Approvals" ? "approval" : "draft", [post.id])}>
          {tab==="Approvals" ? <X size={16}/> : <Trash2 size={16}/>}
        </button>}
      </div>) : <p className="studio-empty">{tab==="Approvals" ? "No pending approval requests." : "No matching posts."}</p>}
    </section>;
  }

  return <div className="studio-page">
    <input type="file" hidden ref={picker} accept="image/png,image/jpeg,image/webp,image/gif,video/mp4,video/webm" multiple onChange={event=>{if(event.target.files)void upload(event.target.files);}}/>
    <div className="studio-top"><div className="studio-tabs" role="group" aria-label="Content Studio sections">{tabs.map(([label,Icon])=><button key={label} aria-pressed={tab===label} onClick={()=>setTab(label)}><Icon/>{label}{label==="Drafts" ? ` (${drafts.length})` : label==="Approvals" ? ` (${approvals.length})` : ""}</button>)}</div><div className="studio-new"><button className="dash-primary" onClick={()=>openComposer()}><Plus/> New Content</button><button aria-label="More new content options" aria-expanded={newMenu} onClick={()=>setNewMenu(!newMenu)}><ChevronDown/></button>{newMenu && <div className="studio-new-menu"><button onClick={()=>{setNewMenu(false);picker.current?.click();}}>Upload Media</button><button onClick={()=>{setNewMenu(false);setTab("AI Writer");}}>Write with AI</button><button onClick={()=>{setNewMenu(false);picker.current?.click();}}>Upload Image</button></div>}</div></div>
    <div className="studio-metrics">{metrics.map(({label,value,icon:Icon,color})=><button className={`studio-metric studio-metric--${color}`} key={label} onClick={()=>{setKind(label==="Images"?"image":label==="Videos"?"video":"All Content");setTab(label==="Drafts"?"Drafts":"Library");}}><span><Icon/></span><div><strong>{value}</strong><small>{label}</small></div></button>)}<div className="studio-metric studio-storage"><span><CloudUpload/></span><div><strong>Storage Usage</strong><small>{amount} / 10 GB <b>{storage}%</b></small><progress aria-label="Preview storage usage" max={10*1024**3} value={bytes}/></div></div></div>
    {tab==="Library" || tab==="Media" ? <div className="studio-columns"><div>{library}<div className="studio-lower">
      <section className={`dash-panel studio-drop ${dragging?"is-dragging":""}`} onDragOver={event=>{event.preventDefault();setDragging(true);}} onDragLeave={event=>{if(!event.currentTarget.contains(event.relatedTarget as Node|null))setDragging(false);}} onDrop={event=>{event.preventDefault();setDragging(false);void upload(event.dataTransfer.files);}}>
        <div className="studio-drop-art" aria-hidden="true"><Image/><Play/><i/></div><div><h2>Drag & Drop to Organize</h2><CloudUpload/><p>Drag & drop images, videos, or files here</p><span>or</span><button className="dash-primary" disabled={busy} onClick={()=>picker.current?.click()}>{busy?"Saving…":"Browse Files"}</button></div>
      </section>
      <section className="dash-panel studio-quick"><header className="studio-title"><Zap/><h2>Quick Actions</h2></header>
        <button onClick={()=>setTab("AI Writer")}><WandSparkles/>Create Post with AI</button><button onClick={()=>setDialog({kind:"article"})}><FileText/>Turn Article into Post</button><button onClick={()=>picker.current?.click()}><Image/>Upload Image</button><button onClick={()=>notify("Video generation is not integrated.")}><Play/>Video generation unavailable</button>
      </section></div></div><aside className="studio-right">{writerPanel}{ideasPanel}{reviews(visiblePosts.slice(0,3))}{query && published.length > 0 && reviews(published,true,"Published Posts")}</aside></div> :
      <div className="studio-focused">{tab==="AI Writer"?writerPanel:tab==="Ideas"?ideasPanel:<>{reviews(visibleReviews,true)}{tab==="Drafts" && published.length>0 && reviews(published,true,"Published Posts")}</>}</div>}
    {dialog && <StudioDialog title={dialog.kind==="remove"?dialog.title:dialog.kind==="article"?"Turn Article into Post":dialog.kind==="asset"?dialog.asset.name:dialog.kind==="review"?dialog.post.title:dialog.video?"Video generation unavailable":"Upload Image"} close={()=>setDialog(null)}>
      {dialog.kind==="remove" && <div className="studio-confirm">
        <p>{dialog.message}</p>
        {version !== dialog.request.version ? <p role="alert">The workspace changed. Close this dialog and check the item again.</p> :
          removalError && <p role="alert">{removalError}</p>}
        <div className="dash-modal__buttons">
          <button className="dash-text-button" disabled={busy} onClick={()=>setDialog(null)}>Cancel</button>
          <button className="studio-danger" disabled={busy || version!==dialog.request.version}
            onClick={()=>void removeContent(dialog)}>{busy ? "Removing…" : dialog.title}</button>
        </div>
      </div>}
      {dialog.kind==="article" && <form className="dash-form" onSubmit={convertArticle}><label>Article title<input name="title" maxLength={120} required/></label><label>Article text<textarea name="article" rows={7} maxLength={12000} required/></label><button className="dash-primary" disabled={busy}>{busy?"Writing…":"Create draft from article"}</button></form>}
      {dialog.kind==="asset" && <><div className="studio-dialog-media"><Thumbnail asset={dialog.asset} controls/></div>{dialog.asset.artwork !== undefined && <p className="studio-empty">Sample cover artwork.</p>}<button className="dash-primary" onClick={()=>useAsset(dialog.asset)}>Use in Create Post</button>
        <button className="studio-danger" onClick={()=>confirmRemoval("media",[dialog.asset.id])}>Delete {dialog.asset.kind}</button></>}
      {dialog.kind==="review" && <div className="studio-review-dialog"><p>{dialog.post.body}</p><button className="dash-primary" onClick={()=>openComposer(dialog.post)}>Open in Create Post</button>{dialog.post.status==="Draft" && <button className="studio-danger" onClick={()=>confirmRemoval("draft",[dialog.post.id])}>Delete draft</button>}
        {dialog.post.status==="Draft" && dialog.post.approval==="Pending" && <button className="studio-danger" onClick={()=>confirmRemoval("approval",[dialog.post.id])}>Withdraw request</button>}
        {dialog.post.workflowId && !dialog.post.reviewPassed && <p>This draft needs revision before approval. Check History → Activity for details.</p>}
        {dialog.post.workflowId && dialog.post.reviewPassed && <p>See the automated review in AI Agents.{dialog.post.reviewScore!=null ? " Score: "+dialog.post.reviewScore+"/100." : ""}</p>}{dialog.post.reviewPassed&&dialog.post.approval==="Pending"&&<button className="dash-primary" onClick={()=>void approveDraft(dialog.post.id).then(()=>{setDialog(null);notify("Draft approved.");}).catch(failure=>notify(errorText(failure)))}>Approve reviewed draft</button>}{dialog.post.status === "Draft" && !dialog.post.workflowId && <button className="dash-primary" onClick={()=>{const approval=dialog.post.approval==="Pending"?"Approved":"Pending";const action = approval === "Approved" && dialog.post.platform === "LinkedIn"
          ? approveDraft(dialog.post.id)
          : upsert({...dialog.post, approval});
        void action.then(()=>{setDialog(null);notify(approval==="Approved"?"Approved.":"Submitted for review.");}).catch(failure=>notify(errorText(failure)));}}>{dialog.post.approval==="Pending"?"Approve":dialog.post.approval==="Approved"?"Request another review":"Request approval"}</button>}</div>}

    </StudioDialog>}
  </div>;
}
