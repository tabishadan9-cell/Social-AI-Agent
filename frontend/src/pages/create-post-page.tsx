import { errorText, type Brief } from "@/services/api";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  AlignLeft, ArrowRight, BarChart3, Bold, CalendarDays, Check, ChevronDown, Clock3, CloudUpload, CodeXml,
  Eye, Folder, ImagePlus, Italic, LayoutTemplate, Link2, List, ListOrdered, MessageSquare, Monitor,
  MousePointerClick, Pencil, Plus, Quote, RefreshCw, Repeat2, Send, Smartphone, Sparkles, ThumbsUp, Underline, X,
} from "lucide-react";
import robot from "@/assets/dashboard-robot.png";
import studioSheet from "@/assets/studio-library.png";
import { addMedia, getMedia } from "@/services/composer-media";
import { platforms, type ComposerMedia, type Platform, type Post } from "@/store/dashboard-data";
import "./create-post-page.css";

const exampleTitle = "🚀 Why Agentic AI is the Next Big Shift";
const exampleBody = "Traditional AI gives answers, but Agentic AI can plan, use tools, and complete multi-step tasks on its own. It’s like having a digital teammate that gets work done while you focus on bigger goals.";
const sampleMedia: ComposerMedia[] = [{ id: "sample-chip", name: "AI chip", kind: "image" }, { id: "sample-agent", name: "AI agent", kind: "image" }];
const channels: Platform[] = ["LinkedIn", "Facebook", "Instagram", "X (Twitter)"];
const hashtags = ["#AgenticAI", "#ArtificialIntelligence", "#AIEngineering", "#Automation", "#Python", "#GenerativeAI", "#MachineLearning", "#FutureOfWork"];
const timezones = [["Asia/Karachi", "Asia/Karachi (PKT)"], ["UTC", "UTC"], ["America/New_York", "America/New_York"], ["Europe/London", "Europe/London"]] as const;
const tabs = [["Compose", Pencil], ["AI Generate", Sparkles], ["Templates", LayoutTemplate], ["Saved Drafts", Folder]] as const;
type Tab = typeof tabs[number][0];
type Tool = "accounts" | "link" | "poll" | "cta" | "comment";
type SaveStatus = Post["status"];

export function ChannelBadge({ channel }: { channel: Platform }) {
  const style = channel === "LinkedIn" ? "linkedin" : channel === "Facebook" ? "facebook" : channel === "Instagram" ? "instagram" : "x";
  return <span className={`compose-channel-icon compose-channel-icon--${style}`} aria-hidden="true">{channel === "Instagram" ? <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5"><rect x="3" y="3" width="14" height="14" rx="4"/><circle cx="10" cy="10" r="3"/><circle cx="14" cy="6" r=".6" fill="currentColor"/></svg> : channel === "LinkedIn" ? "in" : channel === "Facebook" ? "f" : "𝕏"}</span>;
}

function MediaPreview({ media, hero = false }: { media: ComposerMedia; hero?: boolean }) {
  const [url, setUrl] = useState("");
  const isSample = media.artwork !== undefined || media.id.startsWith("sample-");
  useEffect(() => {
    if (isSample) return;
    let active = true;
    let objectUrl = "";
    setUrl("");
    getMedia(media.id).then(blob => {
      if (blob && active) { objectUrl = URL.createObjectURL(blob); setUrl(objectUrl); }
    }).catch(() => {});
    return () => { active = false; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [media.id, isSample]);

  if (media.artwork !== undefined) {
    const position = `${(media.artwork % 4) * 100 / 3}% ${media.artwork < 4 ? 0 : 100}%`;
    return <div className="compose-media-sample" role="img" aria-label={media.name} style={{ backgroundImage: `url(${studioSheet})`, backgroundSize: "400% 200%", backgroundPosition: position }} />;
  }
  if (media.id === "sample-chip") return <div className="compose-media-sample compose-media-sample--chip" role="img" aria-label="Glowing AI chip"><span>AI</span></div>;
  if (media.id === "sample-agent") return <div className={`compose-media-sample compose-media-sample--agent ${hero ? "compose-media-sample--hero" : ""}`}>
    <img src={robot} alt="A 3D social media robot" />
    {hero && <ul><li>Plan</li><li>Use Tools</li><li>Take Action</li><li>Complete Task</li></ul>}
  </div>;
  if (!url) return <div className="compose-media-missing">{media.name}</div>;
  return media.kind === "video" ? <video src={url} controls={hero} muted={!hero} preload="metadata" /> : <img src={url} alt={media.name} />;
}

function ComposerDialog({ label, children, close }: { label: string; children: ReactNode; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog aria-label={label} ref={dialog} className="dash-modal" onClose={close}>
    <header><h2>{label}</h2><button type="button" className="dash-icon-button" onClick={close} aria-label="Close dialog"><X size={17}/></button></header>
    {children}
  </dialog>;
}

function todayPlus(days: number) {
  const date = new Date();
  date.setDate(date.getDate() + days);
  const part = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${part(date.getMonth() + 1)}-${part(date.getDate())}`;
}

function htmlFor(title: string, body: string) {
  const container = document.createElement("div");
  const heading = document.createElement("strong");
  heading.textContent = title;
  container.append(heading, document.createElement("br"), document.createTextNode(body));
  return container.innerHTML;
}

function cleanHtml(html: string) {
  const parsed = new DOMParser().parseFromString(html, "text/html");
  const allowed = new Set(["B","STRONG","I","EM","U","P","DIV","SPAN","FONT","BR","UL","OL","LI","BLOCKQUOTE","A","CODE","PRE","H2","H3"]);
  for (const node of [...parsed.body.querySelectorAll("*")]) {
    if (!allowed.has(node.tagName)) { node.replaceWith(document.createTextNode(node.textContent ?? "")); continue; }
    const href = node.getAttribute("href");
    for (const attribute of [...node.attributes]) node.removeAttribute(attribute.name);
    if (node.tagName === "A" && href && /^https?:\/\//i.test(href)) node.setAttribute("href", href);
  }
  return parsed.body.innerHTML;
}

function previewBody(html: string) {
  const root = new DOMParser().parseFromString(cleanHtml(html), "text/html").body;
  const nodes = [...root.childNodes];
  const first = nodes.findIndex(node => (node.textContent ?? "").trim() !== "");
  if (first < 0) return "";
  const later = nodes.slice(first + 1);
  const separator = later.find(node => node instanceof HTMLElement && node.tagName === "BR");
  const block = later.find(node => node instanceof HTMLElement && ["DIV", "P", "UL", "OL", "BLOCKQUOTE", "PRE", "H2", "H3"].includes(node.tagName));
  const holder = document.createElement("div");
  const range = root.ownerDocument.createRange();
  if (separator && (!block || nodes.indexOf(separator) < nodes.indexOf(block))) range.setStartAfter(separator);
  else if (block) range.setStartBefore(block);
  else return "";
  range.setEnd(root, nodes.length);
  holder.append(range.cloneContents());
  return holder.textContent?.trim() ? holder.innerHTML : "";
}

export function CreatePostPage({ name, drafts, connections, toggleConnection, onSave, notify, initialDraft, canUsePlatform, generateDraft }: {
  initialDraft?: Post; name: string; drafts: Post[]; connections: Record<Platform, boolean>; toggleConnection: (platform: Platform) => void;
  canUsePlatform: (platform: Platform, permission: "schedule" | "post") => boolean;
  onSave: (post: Post) => Promise<Post>; generateDraft:(topic:string,platform:string,options?:Brief["writing"])=>Promise<Post>; notify: (message: string) => void;
}) {
  const [tab, setTab] = useState<Tab>("Compose");
  const [tool, setTool] = useState<Tool | null>(null);
  const [target, setTarget] = useState<Platform[]>(() => channels.filter(channel=>connections[channel]));
  const [preview, setPreview] = useState<Platform>("LinkedIn");
  const [mobile, setMobile] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [media, setMedia] = useState<ComposerMedia[]>([]);
  const [activeMedia, setActiveMedia] = useState("");
  const [html, setHtml] = useState("");
  const [text, setText] = useState("");
  const [date, setDate] = useState(() => todayPlus(1));
  const [time, setTime] = useState("10:00");
  const [zone, setZone] = useState<string>("Asia/Karachi");
  const [schedule, setSchedule] = useState(true);
  const [draftId, setDraftId] = useState<string>();
  const [provenance,setProvenance]=useState<Pick<Post,"workflowId"|"reviewScore"|"reviewPassed">>({});
  const [saving,setSaving]=useState(false);
  const [generating,setGenerating]=useState(false);
  const [approval, setApproval] = useState<Post["approval"]>();
  const [poll, setPoll] = useState<{ question: string; options: string[] }>();
  const [cta, setCta] = useState<{ label: string; url: string }>();
  const [tagOffset, setTagOffset] = useState(0);
  const [liked, setLiked] = useState(false);
  const [reposted, setReposted] = useState(false);
  const [comments, setComments] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false);
  const [menu, setMenu] = useState(false);
  const editor = useRef<HTMLDivElement>(null);
  const selection = useRef<Range | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (tab === "Compose" && editor.current) editor.current.innerHTML = html;
    selection.current = null;
    // Restore the editor only when remounting it, so typing keeps its caret.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab]);

  useEffect(() => { if (initialDraft) loadDraft(initialDraft); }, [initialDraft]);

  const image = media.find(item => item.id === activeMedia) ?? media.at(-1);
  const [title, ...lines] = text.trim().split("\n");
  const body = lines.join("\n").trim();
  const formattedBody = previewBody(html);
  const useText = (nextHtml: string, nextText: string) => {
    setHtml(nextHtml); setText(nextText); setError("");
    if (editor.current) editor.current.innerHTML = nextHtml;
  };
  function syncEditor() {
    const element = editor.current;
    if (!element) return;
    const value = element.innerText;
    if (value.length > 3000) {
      element.textContent = value.slice(0, 3000);
      notify("Post content is limited to 3,000 characters.");
    }
    setText(element.innerText); setHtml(cleanHtml(element.innerHTML)); setError("");
  }
  function rememberSelection() {
    const selected = window.getSelection();
    if (selected?.rangeCount && editor.current?.contains(selected.anchorNode)) selection.current = selected.getRangeAt(0).cloneRange();
  }
  function format(command: string, value?: string) {
    const el = editor.current;
    if (!el) return;
    el.focus();
    const selected = window.getSelection();
    if (selected && selection.current && el.contains(selection.current.commonAncestorContainer)) {
      selected.removeAllRanges();
      selected.addRange(selection.current);
    }
    document.execCommand(command, false, value);
    syncEditor();
    rememberSelection();
  }

  function selectPlatform(platform: Platform) {
    if (!connections[platform]) { setTool("accounts"); return; }
    setTarget(target.includes(platform) ? target.filter(item => item !== platform) : [...target, platform]);
    setPreview(platform);
    setError("");
  }
  function populate(topic: string, style = "Insight") {
    const subject = topic.trim() || "Agentic AI";
    const heading = style === "Announcement" ? `✨ Introducing ${subject}` : style === "Question" ? `💬 What’s your take on ${subject}?` : `🚀 What to know about ${subject}`;
    const copy = style === "Question" ? `One useful way to explore ${subject} is to start with a small, practical example. What has worked for you so far?` : `Start with one concrete goal for ${subject}. Try a small experiment, share the result with your team, and use what you learned to improve the next version. What would you try first?`;
    useText(htmlFor(heading, copy), heading + "\n" + copy);
    setTab("Compose");
    notify("Template is ready to edit.");
  }
  async function upload(files: FileList | null) {
    if (!files?.length) return;
    setUploading(true);
    try {
      const accepted = [...files].filter(file => /^(image\/(png|jpeg|webp|gif)|video\/(mp4|webm))$/.test(file.type) && file.size <= 100 * 1024 * 1024);
      if (accepted.length < files.length) notify("Use PNG, JPG, WebP, GIF, MP4, or WebM files up to 100 MB.");
      const additions = await Promise.all(accepted.map(addMedia));
      setMedia(current => [...current, ...additions]);
      if (additions.length) setActiveMedia(additions[0].id);
    } catch { notify("The browser could not save this media. Try a smaller file."); }
    finally { setUploading(false); if (fileInput.current) fileInput.current.value = ""; }
  }
  function insertTag(tag: string) {
    if (text.split(/\s+/).some(word => word.toLowerCase() === tag.toLowerCase())) return;
    const next = text + (text ? " " : "") + tag;
    if (next.length > 3000) { notify("Post content is limited to 3,000 characters."); return; }
    const span = document.createElement("span"); span.textContent = (text ? " " : "") + tag;
    useText(html + span.outerHTML, next);
  }
  async function runWriter(topic:string,style:string){
    if(generating)return;
    setError("");
    setGenerating(true);
    try { loadDraft(await generateDraft(topic+"\nPost style: "+style,preview)); }
    catch(error){setError(errorText(error));}
    finally{setGenerating(false);}
  }

  async function save(status: SaveStatus) {
    if(saving)return;
    if(status==="Published"){setError("Live publishing is not implemented. Save a draft or schedule it in your workspace.");return;}

    setMenu(false);
    const selected = target.filter(platform => connections[platform]);
    if (!text.trim()) { setError("Write some post content first."); setTab("Compose"); return; }
    if (!selected.length && status !== "Draft") { setError("Select at least one connected platform."); setTab("Compose"); return; }
    if (status !== "Draft" && (approval === "Pending" || (selected.includes("LinkedIn") && approval !== "Approved"))) {
      setError("Save a draft and approve it in Content Studio before scheduling.");
      return;
    }
    if (status !== "Draft" && selected.some(platform=>!canUsePlatform(platform,status === "Scheduled" ? "schedule" : "post"))) { setError("One or more selected platforms are missing the required account permission."); return; }
    if (status === "Scheduled" && (!date || !time)) { setError("Choose a date and time to schedule your post."); return; }
    if (status === "Scheduled") {
      const now = new Intl.DateTimeFormat("sv-SE", { timeZone: zone, dateStyle: "short", timeStyle: "short", hourCycle: "h23" }).format(new Date()).replace(" ", "T");
      if (`${date}T${time}` <= now) { setError("Choose a future date and time in the selected time zone."); return; }
    }
    const id = draftId ?? crypto.randomUUID();
    setSaving(true);
    try {
      const saved = await onSave({
        id, ...provenance, approval, title: title.trim().slice(0, 120),
        body: title.trim().length > 120 ? text.trim() : body,
        platform: selected[0] ?? target[0] ?? "LinkedIn",
        selectedPlatforms: status === "Draft" ? (target.length ? target : [preview]) : selected,
        date: status === "Scheduled" ? `${date}T${time}` : "", timezone: zone, status,
        composer: { html, media, activeMedia, poll, cta, date, time },
      });
      setError("");
      setDraftId(saved.id);
      setApproval(saved.approval);
      setProvenance({workflowId:saved.workflowId, reviewScore:saved.reviewScore, reviewPassed:saved.reviewPassed});
      notify(status === "Draft" ? "Draft saved." : "Post scheduled.");
    } catch(failure){setError(errorText(failure));} finally {setSaving(false);}
  }
  function loadDraft(post: Post) {
    setProvenance({workflowId:post.workflowId,reviewScore:post.reviewScore,reviewPassed:post.reviewPassed});
    const draft = post.composer;
    setDraftId(post.id); setApproval(post.approval); setTarget(post.selectedPlatforms ?? [post.platform]); setPreview(post.platform);
    setMedia(draft?.media ?? []); setActiveMedia(draft?.activeMedia ?? "");
    setPoll(draft?.poll); setCta(draft?.cta); setZone(post.timezone ?? "Asia/Karachi");
    setDate(post.date.slice(0, 10) || draft?.date || todayPlus(1));
    setTime(post.date.slice(11, 16) || draft?.time || "10:00");
    const content = post.body.startsWith(post.title) ? post.body : [post.title, post.body].filter(Boolean).join("\n");
    useText(draft?.html ? cleanHtml(draft.html) : htmlFor(post.title, post.body), content);
    setTab("Compose");
  }
  function submitTool(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const get = (key: string) => String(values.get(key) ?? "").trim();
    if (tool === "poll") setPoll({ question: get("question"), options: [get("option1"), get("option2")] });
    if (tool === "cta" || tool === "link") {
      const url = get("url");
      if (!/^https?:\/\//i.test(url)) { notify("Enter an HTTP or HTTPS link."); return; }
      if (tool === "cta") setCta({ label: get("label"), url });
            else requestAnimationFrame(() => {
        if (selection.current && !selection.current.collapsed) format("createLink", url);
        else {
          const link = document.createElement("a");
          link.href = url;
          link.textContent = url;
          format("insertHTML", link.outerHTML);
        }
      });
    }
    if (tool === "comment") setComments(current => [...current, get("comment")]);
    setTool(null);
  }

  return <div className="compose-layout">
    <section className="dash-panel compose-panel" aria-label="Post composer">
      <div className="compose-tabs" role="group" aria-label="Composer tools">{tabs.map(([label, Icon]) => <button key={label} aria-pressed={tab === label} onClick={() => setTab(label)}><Icon/>{label}{label === "Saved Drafts" && ` (${drafts.length})`}</button>)}</div>
      {tab === "Compose" && <>
        <div className="compose-line"><h2>Select Platforms</h2><button className="compose-text" onClick={() => setTool("accounts")}>Connect Accounts <ArrowRight/></button></div>
        <div className="compose-platforms">{channels.map(channel => <button className="compose-platform" key={channel} aria-pressed={target.includes(channel) && connections[channel]} onClick={() => selectPlatform(channel)}><ChannelBadge channel={channel}/>{target.includes(channel) && connections[channel] && <Check className="compose-platform__check"/>}<span>{channel === "X (Twitter)" ? "X" : channel}</span></button>)}<button className="compose-platform" onClick={() => setTool("accounts")}><span className="compose-platform-add"><Plus/></span><span>Add Platform</span></button></div>
        <div className="compose-line"><h2 id="compose-content">Post Content</h2><button className="compose-improve" onClick={() => {
          if (!text.trim()) { notify("Write a draft before improving it."); return; }
          void runWriter("Improve this draft for clarity and preserve only supported claims: "+text, "Revision");
        }}><Sparkles/> Improve</button></div>
        <div className="compose-editor">
          <div className="compose-toolbar" role="group" aria-label="Text formatting">
            <select aria-label="Text style" defaultValue="div" onChange={event => format("formatBlock", event.target.value)}><option value="div">Normal</option><option value="h2">Heading</option><option value="h3">Subheading</option></select>
            {([[Bold,"Bold","bold"],[Italic,"Italic","italic"],[Underline,"Underline","underline"],[AlignLeft,"Align left","justifyLeft"],[List,"Bulleted list","insertUnorderedList"],[ListOrdered,"Numbered list","insertOrderedList"]] as const).map(([Icon,label,command]) => <button key={label} type="button" title={label} aria-label={label} onMouseDown={event => event.preventDefault()} onClick={() => format(command)}><Icon/></button>)}
            <button type="button" aria-label="Insert link" title="Insert link" onMouseDown={event => event.preventDefault()} onClick={() => { rememberSelection(); setTool("link"); }}><Link2/></button>
            <button type="button" aria-label="Insert image" title="Insert image" onClick={() => fileInput.current?.click()}><ImagePlus/></button>
            <button type="button" aria-label="Code block" title="Code block" onMouseDown={event => event.preventDefault()} onClick={() => format("formatBlock", "pre")}><CodeXml/></button>
            <button type="button" aria-label="Quote" title="Quote" onMouseDown={event => event.preventDefault()} onClick={() => format("formatBlock", "blockquote")}><Quote/></button>
          </div>
          <div ref={editor} contentEditable suppressContentEditableWarning role="textbox" aria-labelledby="compose-content" aria-multiline="true" className="compose-editable" onInput={syncEditor} onKeyUp={rememberSelection} onMouseUp={rememberSelection} onPaste={event => { event.preventDefault(); document.execCommand("insertText", false, event.clipboardData.getData("text/plain")); syncEditor(); }}/>
          <span className="compose-count">{text.length.toLocaleString()} / 3,000</span>
        </div>
        <div className="compose-media">
          <input ref={fileInput} type="file" hidden multiple accept="image/png,image/jpeg,image/webp,image/gif,video/mp4,video/webm" onChange={event => void upload(event.currentTarget.files)}/>
          {media.map((item, index) => <div key={item.id} className="compose-media-tile">
            <button type="button" className="compose-media-select" onClick={() => setActiveMedia(item.id)} aria-label={`Preview ${item.name}`}><MediaPreview media={item}/></button>
            <button type="button" className="compose-media-remove" aria-label={`Remove ${item.name}`} onClick={() => setMedia(current => current.filter(entry => entry.id !== item.id))}><X/></button>
            {index === 0 && <span className="compose-media-index">{index + 1}</span>}
          </div>)}
          <button className="compose-uploader" disabled={uploading} onClick={() => fileInput.current?.click()}><CloudUpload/><strong>{uploading ? "Saving media…" : "Upload Media"}</strong><span>Images / Videos</span><small>Up to 100 MB per file</small></button>
        </div>
        <div className="compose-actions"><button onClick={() => fileInput.current?.click()}><Plus/> Add Media</button><button onClick={() => setTool("poll")}><BarChart3/> {poll ? "Edit Poll" : "Add Poll"}</button><button onClick={() => setTool("cta")}><MousePointerClick/> {cta ? "Edit CTA" : "Add CTA"}</button><button className="dash-primary" onClick={() => setTab("AI Generate")}><Sparkles/> Generate with AI</button></div>
        <div className="compose-hashtags"><div className="compose-line"><h2><span>#</span> Hashtag Suggestions</h2><button aria-label="Refresh hashtag suggestions" title="Refresh suggestions" onClick={() => setTagOffset((tagOffset + 3) % hashtags.length)}><RefreshCw/></button></div><div>{Array.from({ length: 5 }, (_, index) => hashtags[(tagOffset + index) % hashtags.length]).map(tag => <button key={tag} onClick={() => insertTag(tag)}>{tag}</button>)}</div></div>
      </>}
      {tab === "AI Generate" && <form className="dash-form compose-alt" onSubmit={event => { event.preventDefault(); const values = new FormData(event.currentTarget); void runWriter(String(values.get("topic")), String(values.get("style"))); }}><h2>Generate a post</h2><label>Topic<input name="topic" required maxLength={110} placeholder="e.g. Agentic AI for small teams"/></label><label>Post style<select name="style"><option>Insight</option><option>Announcement</option><option>Question</option></select></label><button className="dash-primary" disabled={generating}><Sparkles size={14}/> {generating?"Writing…":"Generate draft"}</button><p>Runs the Writer and the Review Agent.</p></form>}
      {tab === "Templates" && <div className="compose-alt"><h2>Start with a template</h2><div className="compose-template-grid">{["Insight","Announcement","Question"].map(style => <button key={style} onClick={() => populate("Agentic AI", style)}><LayoutTemplate size={18}/><strong>{style}</strong><span>Use template</span></button>)}</div></div>}
      {tab === "Saved Drafts" && <div className="compose-alt"><h2>Saved Drafts</h2>{!drafts.length && <p>Save a draft from the Schedule & Publish menu to see it here.</p>}{drafts.map(post => <button className="compose-draft" key={post.id} onClick={() => loadDraft(post)}><Folder size={15}/>{post.title}<ArrowRight size={14}/></button>)}</div>}
    </section>
    <div className="compose-side">
      <section className="dash-panel compose-preview-panel" aria-label="Post preview">
        <div className="compose-card-heading"><Eye/><h2>Post Preview</h2><div className="compose-devices"><button aria-label="Desktop preview" aria-pressed={!mobile} onClick={() => setMobile(false)}><Monitor/></button><button aria-label="Mobile preview" aria-pressed={mobile} onClick={() => setMobile(true)}><Smartphone/></button></div></div>
        <div className="compose-preview-tabs" role="group" aria-label="Preview platform">{channels.map(channel => <button key={channel} aria-label={channel} aria-pressed={preview === channel} onClick={() => { setPreview(channel); setExpanded(false); }}><ChannelBadge channel={channel}/>{channel !== "X (Twitter)" && <span>{channel}</span>}</button>)}</div>
        <article className={`compose-feed ${mobile ? "compose-feed--mobile" : ""}`} aria-label={`${preview} post preview`}>
          <div className="compose-feed-person"><span className="compose-avatar">{name.slice(0,1).toUpperCase()}</span><div><strong>{name} <small>· You</small></strong><span>AI Engineer | Software Engineer</span><span>now · ◉</span></div></div>
          <strong className="compose-feed-title">{title || "Your post title"}</strong>
          {body && <div className="compose-feed-copy"><div className={expanded ? "compose-feed-body" : "compose-feed-body is-clamped"}>{formattedBody ? <div dangerouslySetInnerHTML={{ __html: formattedBody }} /> : body}</div>{body.length > 100 && <button onClick={() => setExpanded(!expanded)}>{expanded ? "show less" : "…see more"}</button>}</div>}
          {image && <div className="compose-feed-media"><MediaPreview media={image} hero/></div>}
          {poll && <div className="compose-feed-extra"><strong>{poll.question}</strong>{poll.options.map((option, index) => <div key={index}>{option}</div>)}</div>}
          {cta && <div className="compose-feed-extra"><button title={cta.url} onClick={() => void navigator.clipboard.writeText(cta.url).then(() => notify("CTA link copied.")).catch(() => notify("Clipboard is unavailable."))}>{cta.label} <ArrowRight size={12}/></button></div>}
          <div className="compose-feed-actions"><button aria-pressed={liked} onClick={() => setLiked(!liked)}><ThumbsUp/>{liked ? "Liked" : "Like"}</button><button onClick={() => setTool("comment")}><MessageSquare/>Comment{comments.length ? ` (${comments.length})` : ""}</button><button aria-pressed={reposted} onClick={() => { setReposted(!reposted); notify(reposted ? "Preview repost removed." : "Reposted in this preview."); }}><Repeat2/>Repost</button><button onClick={() => void navigator.clipboard.writeText(text).then(() => notify("Post text copied.")).catch(() => notify("Clipboard is unavailable."))}><Send/>Send</button></div>
          {comments.map((comment,index) => <p className="compose-comment" key={index}><strong>{name}</strong> {comment}</p>)}
        </article>
      </section>
      <section className="dash-panel compose-schedule" aria-label="Schedule and publish">
        <div className="compose-card-heading"><CalendarDays/><h2>Schedule & Publish</h2><label className="compose-switch-label">Schedule <button className="dash-toggle" role="switch" aria-label="Schedule post" aria-checked={schedule} onClick={() => setSchedule(!schedule)}><span/></button></label></div>
        {schedule && <div className="compose-schedule-fields"><label><CalendarDays/><input type="date" aria-label="Post date" value={date} min={todayPlus(0)} onChange={event => setDate(event.target.value)}/></label><label><Clock3/><input type="time" aria-label="Post time" value={time} onChange={event => setTime(event.target.value)}/></label><select aria-label="Post time zone" value={zone} onChange={event => setZone(event.target.value)}>{timezones.map(([value,label]) => <option key={value} value={value}>{label}</option>)}</select></div>}
        {error && <p className="compose-error" role="alert">{error}</p>}
        <div className="compose-submit"><button className="dash-primary" disabled={saving} onClick={() => void save(schedule ? "Scheduled" : "Draft")}><Send/>{saving?"Saving…":schedule ? "Schedule Post" : "Save Draft"}</button><button aria-label="More publishing options" aria-expanded={menu} onClick={() => setMenu(!menu)}><ChevronDown/></button>
          {menu && <div className="compose-submit-menu"><button onClick={() => save("Draft")}>Save as draft</button><button disabled={schedule} onClick={() => void save("Scheduled")}>{schedule ? "Publishing unavailable" : "Schedule post"}</button></div>}
        </div>
      </section>
    </div>
    {tool && <ComposerDialog label={tool === "accounts" ? "Connect Accounts" : tool === "poll" ? "Add Poll" : tool === "cta" ? "Add CTA" : tool === "link" ? "Insert Link" : "Add Comment"} close={() => setTool(null)}>
      {tool === "accounts" ? <div className="compose-connect">{platforms.map(platform => <div key={platform}><ChannelBadge channel={platform}/><span>{platform}</span><button className="dash-toggle" role="switch" aria-label={platform} aria-checked={connections[platform]} onClick={() => toggleConnection(platform)}><span/></button></div>)}<p>Connections are simulated in this frontend preview.</p></div> :
      <form className="dash-form" onSubmit={submitTool}>
        {tool === "poll" && <><label>Question<input name="question" defaultValue={poll?.question} required maxLength={120}/></label><label>Option 1<input name="option1" defaultValue={poll?.options[0]} required maxLength={60}/></label><label>Option 2<input name="option2" defaultValue={poll?.options[1]} required maxLength={60}/></label></>}
        {tool === "cta" && <label>Button label<input name="label" defaultValue={cta?.label} required maxLength={35}/></label>}
        {(tool === "cta" || tool === "link") && <label>Link URL<input name="url" type="url" defaultValue={tool === "cta" ? cta?.url : undefined} required placeholder="https://example.com"/></label>}
        {tool === "comment" && <label>Comment<textarea name="comment" required maxLength={500}/></label>}
        <div className="dash-modal__buttons">{((tool === "poll" && poll) || (tool === "cta" && cta)) && <button className="dash-text-button" type="button" onClick={() => { if (tool === "poll") setPoll(undefined); else setCta(undefined); setTool(null); }}>Remove</button>}<button className="dash-primary" type="submit">Save</button></div>
      </form>}
    </ComposerDialog>}
  </div>;
}
