import { AutomationPanel, type HistoryRemoval } from './automation-panel';
import { KnowledgeSettings } from "./knowledge-settings";
import { useWorkspace } from "@/hooks/use-workspace";
import { errorText, platformSlug, send, startRun, waitForRun, type Brief, type User } from "@/services/api";
import accountsRobot from "@/assets/accounts-robot.png";
import { SettingsPage } from "./settings-page";
import settingsRobot from "@/assets/settings-robot.png";
import { defaultPreferences, ruleActions, type Preferences, type RuleAction } from "@/store/settings-data";
import { AnalyticsPage } from "./analytics-page";
import analyticsRobot from "@/assets/analytics-robot.png";
import { AiAgentsPage } from "./ai-agents-page";
import { AmbientWave } from "@/components/ambient-wave";
import { AccountsPage, type SocialAccount } from "./accounts-page";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  ArrowRight, ArrowUpRight, BarChart3, Bell, Bot, CalendarDays, Check, Camera,
  Circle, ClipboardList, History, Home, Layers, Link2, LogOut, MoreHorizontal, Pencil, Plus,
  Rocket, Search, Settings, Sparkles, Users, X,
} from "lucide-react";
import { PublishingStatus } from './publishing-status';
import { ContentCalendarPage } from "./content-calendar-page";
import { BrandMark } from "@/components/brand-mark";
import robot from "@/assets/dashboard-robot.png";
import { ContentStudioPage } from "./content-studio-page";
import { CreatePostPage } from "./create-post-page";
import { signOut } from "@/services/demo-auth";
import { platforms, type Platform, type Post } from "@/store/dashboard-data";
import "./dashboard-page.css";

const navigation = [
  ["Dashboard", Home], ["Create Post", Pencil], ["Content Studio", Layers], ["Calendar", CalendarDays],
  ["Accounts", Users], ["AI Agents", Bot], ["Analytics", BarChart3], ["History", History], ["Settings", Settings],
] as const;
type View = typeof navigation[number][0];
type Panel = "studio-search" | "search" | "notifications" | "profile" | "post" | "assistant" | null;

const chartSets = {
  "Last 7 Days": { labels: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], values: [.7, 1.4, 1.1, 2, 1.9, 2.8, 3.2] },
  "Last 30 Days": { labels: ["Dec 1", "Dec 7", "Dec 14", "Dec 21", "Dec 28"], values: [.2, 1.5, 1, 2, 1.5, 2.65, 2.05, 2.98, 2.42, 3.6] },
  "Last 90 Days": { labels: ["Oct 1", "Oct 23", "Nov 14", "Dec 6", "Dec 28"], values: [.45, 1.2, .95, 1.5, 1.9, 2.1, 1.95, 2.7, 3.2, 3.9] },
} as const;
type Period = keyof typeof chartSets;

const agentTasks = ["Research topics", "Write platform-specific drafts", "Retrieve photos and diagrams", "Review content", "Schedule posts manually"];

function PlatformIcon({ platform }: { platform: Platform }) {
  const styles = { LinkedIn: "linkedin", "X (Twitter)": "twitter", Instagram: "instagram", Facebook: "facebook" };
  return <span className={`platform-icon platform-icon--${styles[platform]}`} aria-hidden="true">{platform === "LinkedIn" ? "in" : platform === "X (Twitter)" ? "𝕏" : platform === "Instagram" ? <Camera /> : "f"}</span>;
}

function PanelHeading({ icon: Icon, title, children }: { icon: typeof Home; title: string; children?: ReactNode }) {
  return <header className="dash-panel__heading"><span className="dash-panel__icon"><Icon size={15} /></span><h2>{title}</h2>{children}</header>;
}

function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => { ref.current?.showModal(); }, []);
  return (
    <dialog ref={ref} className="dash-modal" aria-labelledby={titleId} onClose={close} onClick={event => {
      if (event.target === event.currentTarget) {
        const bounds = event.currentTarget.getBoundingClientRect();
        if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) close();
      }
    }}>
      <header><h2 id={titleId}>{title}</h2><button className="dash-icon-button" onClick={close} aria-label="Close dialog"><X size={17} /></button></header>
      {children}
    </dialog>
  );
}

function PostImage({ post, detail = false }: { post: Post; detail?: boolean }) {
  const images = post.composer?.media?.filter(item => item.kind === "image" && !item.id.startsWith("sample-")) ?? [];
  const image = images.find(item => item.id === post.composer?.activeMedia) ?? images[0];
  const [failedId, setFailedId] = useState<string>();
  if (!image) return detail ? null : <Layers aria-hidden="true"/>;
  if (failedId === image.id) return detail ? <p>Image unavailable</p> : <Layers aria-label="Image unavailable"/>;
  return <img className={detail ? "post-detail-image" : "post-image"}
    src={"/api/v1/media/" + encodeURIComponent(image.id)} alt={image.name}
    onError={() => setFailedId(image.id)} />;
}

function Performance({ period, setPeriod, posts }: { period: Period; setPeriod: (value: Period) => void; posts:Post[] }) {
  const [active, setActive] = useState<number | null>(null);
  const gradient = useId();
  const fill = useId();
  const days=period==="Last 7 Days"?7:period==="Last 30 Days"?30:90;
  const now=new Date();
  const values=Array.from({length:7},(_,index)=>{
    const end=new Date(now);end.setDate(now.getDate()-Math.round(days*(6-index)/7));end.setHours(23,59,59,999);
    const start=new Date(end);start.setDate(end.getDate()-Math.ceil(days/7)+1);start.setHours(0,0,0,0);
    return {label:end.toLocaleDateString("en-US",{month:"short",day:"numeric"}),total:posts.filter(post=>post.date&&new Date(post.date)>=start&&new Date(post.date)<=end).length};
  });
  const data={labels:values.map(item=>item.label),values:values.map(item=>item.total)};
  const chartScale=Math.max(4, ...data.values);
  const points = data.values.map((value, index) => ({ x: 32 + index * (345 / (data.values.length - 1)), y: 97 - value/chartScale*76, value }));
  const line = points.reduce((path, point, index) => {
    if (index === 0) return `M${point.x},${point.y}`;
    const previous = points[index - 1];
    const mid = (previous.x + point.x) / 2;
    return `${path} C${mid},${previous.y} ${mid},${point.y} ${point.x},${point.y}`;
  }, "");
  const selected = points[active ?? Math.min(points.length - 1, 7)];
  return <section className="dash-panel performance-panel">
    <PanelHeading icon={BarChart3} title="Dated Workspace Posts">
      <select aria-label="Performance period" className="dash-select" value={period} onChange={event => { setActive(null); setPeriod(event.target.value as Period); }}>
        {Object.keys(chartSets).map(key => <option key={key}>{key}</option>)}
      </select>
    </PanelHeading>
    <svg viewBox="0 0 388 122" className="performance-chart" role="img" aria-label={`Content performance for ${period}. Highlight ${selected.value} posts.`} onPointerLeave={() => setActive(null)}>
      <defs>
        <linearGradient id={gradient}><stop stopColor="#be46f7"/><stop offset=".48" stopColor="#785dff"/><stop offset="1" stopColor="#22daed"/></linearGradient>
        <linearGradient id={fill} x1="0" x2="0" y1="0" y2="1" gradientUnits="objectBoundingBox"><stop stopColor="#366ff5" stopOpacity=".5"/><stop offset="1" stopColor="#8b2aff" stopOpacity=".04"/></linearGradient>
      </defs>
      {[0, 1, 2, 3, 4].map(tick => <g key={tick}><text x="6" y={100 - tick * 19}>{Math.round(tick*chartScale/4)}</text><path d={`M32 ${97 - tick * 19} H377`} className="chart-grid"/></g>)}
      {data.labels.map((label, index) => <g key={label}><path d={`M${32 + index * 345 / (data.labels.length - 1)} 21 V97`} className="chart-grid"/><text x={35 + index * 338 / (data.labels.length - 1)} y="116" textAnchor={index === 0 ? "start" : index === data.labels.length - 1 ? "end" : "middle"}>{label}</text></g>)}
      <path d={`${line} L377 97 H32 Z`} fill={`url(#${fill})`}/>
      <path d={line} fill="none" stroke={`url(#${gradient})`} strokeWidth="2.4" />
      <circle cx={selected.x} cy={selected.y} r="4" fill="#e2d5ff" className="chart-dot" />
      <rect x={Math.min(337, Math.max(32, selected.x - 22))} y={Math.max(1, selected.y - 30)} width="44" height="21" rx="6" fill="#8750f1" />
      <text x={Math.min(337, Math.max(32, selected.x - 22)) + 22} y={Math.max(1, selected.y - 30) + 14} textAnchor="middle" className="chart-tooltip">{selected.value}</text>
      {points.map((point, index) => <rect key={point.x} x={point.x - 12} y="4" width="25" height="96" fill="transparent" onPointerEnter={() => setActive(index)} />)}
    </svg>
  </section>;
}

export function DashboardPage({ account, navigateToLogin, creating, setCreating, studio, setStudio, calendar, setCalendar, accounts, setAccounts, agents, setAgents, analytics, setAnalytics, history, setHistory, settings, setSettings }: { account: User; navigateToLogin: () => void; creating: boolean; setCreating: (value: boolean) => void; studio: boolean; setStudio: () => void; calendar: boolean; setCalendar: () => void; accounts: boolean; setAccounts: () => void; agents: boolean; setAgents: () => void; analytics: boolean; setAnalytics: () => void; history: boolean; setHistory: () => void; settings: boolean; setSettings: () => void }) {
  const workspace = useWorkspace(navigateToLogin);
  const [section, setView] = useState<View>("Dashboard");
  const view: View = creating ? 'Create Post' : studio ? 'Content Studio' : calendar ? 'Calendar' : accounts ? 'Accounts' : agents ? 'AI Agents' : analytics ? 'Analytics' : settings ? 'Settings' : history ? 'History' : section;
  const [studioSearch, setStudioSearch] = useState("");
  const [composerDraft, setComposerDraft] = useState<Post>();
  const [panel, setPanel] = useState<Panel>(null);
  useEffect(() => {
    if (!studio) return;
    function shortcut(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); setPanel("studio-search"); }
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, [studio]);
  const [period, setPeriod] = useState<Period>("Last 30 Days");
  const {posts,accounts:socialAccounts,accountNotice,unread}=workspace.state;
  const preferences=workspace.state.preferences ?? defaultPreferences;
  const connections = Object.fromEntries(platforms.map(platform => [platform, socialAccounts.some(account => account.platform === platform && account.enabled)])) as Record<Platform, boolean>;
  const ruleEnabled = (action:RuleAction, fallback=false) => preferences.rules.find(rule=>rule.action===action)?.enabled ?? fallback;
  const auto = !preferences.paused && ruleEnabled("autonomous");
  const [editing, setEditing] = useState<Post | null>(null);
  const [removal, setRemoval] = useState<HistoryRemoval | null>(null);
  const [removing, setRemoving] = useState(false);
  const [historyVersion, setHistoryVersion] = useState(0);

  async function deleteHistory() {
    if (!removal || removing) return;
    setRemoving(true);
    try {
      const {removed} = await send<{removed:number}>("/automation/history/removals", removal);
      setHistoryVersion(value => value + 1);
      setRemoval(null);
      setFeedback(removed ? "History updated." : "No finished entries to delete.");
    } catch (error) {
      setFeedback(errorText(error));
      setRemoval(null);
    } finally {
      setRemoving(false);
    }
  }
  const [search, setSearch] = useState("");
  const [filteredType, setFilteredType] = useState<string | null>(null);
  const [feedback, setFeedback] = useState("");
  const [assistantReply, setAssistantReply] = useState("");
  const displayName = preferences.profile.name || (account ? account.firstName+" "+account.lastName : "Muhammad Tabish Adan");
  const name = preferences.profile.name.trim().split(/\s+/)[0] || account?.firstName || "Tabish";
  const pending = posts.filter(post=>post.approval==="Pending" && post.status==="Draft").length;
  const scheduledCount = posts.filter(post=>post.status==="Scheduled").length;
  const visibleNotices = [
    preferences.notices.scheduled && ruleEnabled("reminders") && scheduledCount>0 && scheduledCount+" posts in your workspace schedule.",
    preferences.notices.approvals && ruleEnabled("reviews",true) && pending>0 && pending+" draft(s) awaiting approval.",
    preferences.notices.accounts && ruleEnabled("accounts",true) && accountNotice,
  ].filter((notice):notice is string=>typeof notice==="string" && Boolean(notice));
  const scheduled = posts.filter(post => post.status === "Scheduled").sort((a, b) => a.date.localeCompare(b.date));
  const nextPost = scheduled[0];
  const nextDate = nextPost ? new Date(nextPost.date).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "";
  const nextTime = nextPost ? new Date(nextPost.date).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }) : "—";
  const showPanel = (next: Panel) => { setPanel(next); setSearch(""); setAssistantReply(""); };
  const navigate = (next: View) => {
    if (next === "Create Post") { launchComposer(); return; }
    if (next === "Content Studio") { setPanel(null); setStudioSearch(""); setStudio(); return; }
    if (next === "Calendar") { setPanel(null); setCalendar(); return; }
    if (next === "Accounts") { setPanel(null); setAccounts(); return; }
    if (next === "AI Agents") { setPanel(null); setAgents(); return; }
    if (next === "Analytics") { setPanel(null); setAnalytics(); return; }
    if (next === "History") { setPanel(null); setHistory(); return; }
    if (next === "Settings") { setPanel(null); setSettings(); return; }
    if (creating || studio || calendar || accounts || agents || analytics || history || settings) setCreating(false);
    setView(next);
    setPanel(null);
  };

  function editPost(post: Post | null) { setEditing(post); showPanel("post"); }
  function launchComposer(post?: Post) {
    setComposerDraft(post);
    setPanel(null);
    setCreating(true);
  }
  async function upsertPosts(items: Post[]) {
    return workspace.commit(current=>{
      const byId = new Map(current.posts.map(post=>[post.id,post]));
      items.forEach(post=>byId.set(post.id,post));
      return {posts:[...byId.values()],unread:true};
    });
  }
  async function upsertPost(post: Post) {
    const saved = await upsertPosts([post]);
    return saved.posts.find(item => item.id === post.id)!;
  }
  function removePost(id:string) {
    void workspace.commit(current=>({posts:current.posts.filter(post=>post.id!==id)}))
      .then(()=>{setPanel(null);setFeedback("Post removed.");}).catch(error=>setFeedback(errorText(error)));
  }
  async function generateDraft(topic:string, platform:string, tone?:Brief["writing"], source?:string[]) {
    const job=await startRun({goal:topic,platform:platformSlug(platform),stages:["writing"],writing:{...tone,count:1,variations:1},source_material:source});
    const run=await waitForRun(job.id);
    const fresh=await workspace.refresh();
    const draft=fresh.posts.find(post=>post.workflowId===run.id);
    if(!draft) throw new Error(run.result?.termination_reason ?? "The workflow did not return a draft.");
    return draft;
  }
  async function logout() {
    try { await signOut(); navigateToLogin(); } catch(error) {setFeedback(errorText(error));}
  }
  async function savePost(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const title = String(values.get("title")).trim();
    if (!title) return;
    const post: Post = { ...editing, id: editing?.id ?? crypto.randomUUID(), title, body: String(values.get("body")).trim(), platform: values.get("platform") as Platform, date: String(values.get("date")), status: values.get("status") as Post["status"] };
    if (editing && post.platform !== editing.platform) post.selectedPlatforms = [post.platform];
    if (post.status !== "Draft" && (post.approval === "Pending" || !canUsePlatform(post.platform,post.status === "Scheduled" ? "schedule" : "post"))) {
      setFeedback(post.approval === "Pending" ? "Approve this draft in Content Studio first." : "This platform is missing the requested account permission."); return;
    }
    if (post.status === "Scheduled" && !post.date) {
      const field = event.currentTarget.elements.namedItem("date");
      if (field instanceof HTMLInputElement) { field.setCustomValidity("Choose a date for the scheduled post."); field.reportValidity(); }
      return;
    }
    if (post.composer && editing && (post.title !== editing.title || post.body !== editing.body || post.date !== editing.date)) {
      const [date, time] = post.date.split("T");
      post.composer = { ...post.composer, html: post.title === editing.title && post.body === editing.body ? post.composer.html : "", date: date || post.composer.date, time: time?.slice(0, 5) || post.composer.time };
    }
    try {
      await upsertPost(post);
      setFeedback(post.status === "Scheduled" ? "Post scheduled." : "Draft saved.");
      setPanel(null);
    } catch(error) {setFeedback(errorText(error));}
  }
  function changeAccounts(change:(accounts:SocialAccount[])=>SocialAccount[], message:string) {
    return workspace.commit(current=>({accounts:change(current.accounts),accountNotice:message,unread:true}))
      .then(()=>{setFeedback(message);return true;},error=>{setFeedback(errorText(error));return false;});
  }

  function saveAccount(account: SocialAccount) {
    return changeAccounts(items=>[...items.filter(item=>item.id!==account.id),account], "Account profile saved.");
  }

  function toggleConnection(platform: Platform) {
    const enabled = !connections[platform];
    if (!socialAccounts.some(account => account.platform === platform)) {
      navigate("Accounts");
      setFeedback("Use Add Account to register a workspace profile.");
      return;
    }
    void changeAccounts(items=>items.map(account=>account.platform===platform?{...account,enabled}:account),
      platform+(enabled?" profile enabled.":" profile disabled."));
  }
  function updatePreferences(next:Preferences) {
    return workspace.commit(()=>({preferences:next})).then(()=>true,error=>{setFeedback(errorText(error));return false;});
  }
  async function toggleRule(action:RuleAction) {
    try {
      await workspace.commit(current => {
        const latestPreferences = current.preferences ?? defaultPreferences;
        const existing = latestPreferences.rules.find(rule=>rule.action===action);
        const enabled = !(existing?.enabled ?? (action==="approvals"));
        const rules = existing ? latestPreferences.rules.map(rule=>rule.action===action?{...rule,enabled}:rule)
          : [...latestPreferences.rules,{id:crypto.randomUUID(),label:ruleActions[action],action,enabled}];
        return {preferences:{...latestPreferences,rules}};
      });
    } catch(error) {
      setFeedback(errorText(error));
    }
  }
  function toggleAuto() {
    if(preferences.paused) { setFeedback("Resume automation in Settings first."); return; }
    toggleRule("autonomous");
  }
  function canUsePlatform(platform:Platform, permission:"post"|"schedule") {
    return socialAccounts.some(item=>item.platform===platform && item.enabled && item.permissions[permission]);
  }
  function submitAssistant(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const question = String(new FormData(event.currentTarget).get("question")).trim();
    if (!question) return;
    const local = question.toLowerCase();
    if (/schedule|when|time/.test(local)) setAssistantReply(nextPost ? `Your next scheduled post is “${nextPost.title}” for ${nextPost.platform} at ${nextTime}. Open Calendar to adjust it.` : "There are no scheduled posts. Create a post and choose a date to fill your queue.");
    else if (/draft|write|idea|content/.test(local)) { navigate("AI Agents"); setFeedback("Start a Research or Writer workflow from AI Agents."); }
    else setAssistantReply(`There are ${scheduled.length} scheduled posts and ${Object.values(connections).filter(Boolean).length} enabled workspace profiles. I can suggest a draft or summarize the local schedule.`);
  }

  const stats = [
    { icon: Pencil, label: "Content Created", value: posts.length, detail: "Saved in workspace", color: "violet", target: "Content Studio" },
    { icon: CalendarDays, label: "Scheduled", value: scheduled.length, detail: nextPost ? `Next: ${nextDate}, ${nextTime}` : "No scheduled posts", color: "purple", target: "Calendar" },
    { icon: Rocket, label: "Published", value: posts.filter(post => post.status === "Published").length, detail: "Verified platform posts", color: "cyan", target: "Analytics" },
    { icon: BarChart3, label: "Reviewed", value: posts.filter(post=>post.approval==="Approved").length, detail: "Passed review", color: "indigo", target: "Analytics" },
  ] as const;

  function renderPosts(items: Post[], compact = false) {
    return <div className="post-list">{items.length === 0 && <p className="dash-empty">No posts to show.</p>}
      {items.map(post => <button key={post.id} className="post-row" onClick={() => editPost(post)}>
        <span className="post-thumb"><PostImage post={post}/></span>
        <span className="post-row__description"><strong>{post.title}</strong><small><PlatformIcon platform={post.platform} />{post.platform}{post.date && ` · ${new Date(post.date).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}`}</small></span>
        <span className={`post-badge ${post.status === "Draft" ? "post-badge--draft" : ""}`}>{post.status}</span>
        <MoreHorizontal size={compact ? 13 : 17} />
      </button>)}</div>;
  }
  function renderAccounts() {
    return <div className="account-list">{platforms.map(platform => <div className="account-row" key={platform}>
      <PlatformIcon platform={platform} /><span>{platform}</span>
      <small className={connections[platform] ? "connected" : ""}><i />{connections[platform] ? "Connected" : "Disconnected"}</small>
      <button type="button" role="switch" aria-checked={connections[platform]} aria-label={platform} className="dash-toggle" onClick={() => toggleConnection(platform)}><span /></button>
    </div>)}</div>;
  }
  function renderAssistant() {
    return <section className="dash-panel assistant-panel">
      <PanelHeading icon={Sparkles} title="AI Assistant" />
      <div className="assistant-body">
        <div className="assistant-intro"><div className="assistant-robot"><img src={robot} alt="" /></div><p>Your AI agent for research, writing and review.</p></div>
        <div className="assistant-actions"><ul>{agentTasks.map((task, index) => <li key={task}>{index === 4 && !auto ? <Circle className="agent-inactive" size={13}/> : <Check size={13}/>} {task}</li>)}</ul>
          <button className="dash-primary" onClick={() => showPanel("assistant")}>Ask Anything <Sparkles size={12}/></button>
        </div>
      </div>
    </section>;
  }
  function renderDistribution() {
    const distribution=platforms.map((platform,index)=>({
      name:platform,color:["#9855fc","#06cbe9","#c22aff","#f5a646"][index],
      value:posts.length?Math.round(100*posts.filter(post=>post.platform===platform).length/posts.length):0,
    }));
    const active = distribution.find(item => item.name === filteredType);
    return <section className="dash-panel type-panel">
      <PanelHeading icon={ClipboardList} title="Posts by Platform"><span className="panel-suffix">(Workspace)</span></PanelHeading>
      <div className="type-body"><div className="type-donut"><div><b>{active ? `${active.value}%` : posts.length}</b><span>{active?.name ?? "Posts"}</span></div></div>
        <div className="type-legend">{distribution.map(item => <button key={item.name} onClick={() => setFilteredType(filteredType === item.name ? null : item.name)} aria-pressed={filteredType === item.name}><i style={{ background: item.color }} /><span>{item.name}</span><strong>{item.value}%</strong></button>)}</div>
      </div>
    </section>;
  }
  const performance = <Performance period={period} setPeriod={setPeriod} posts={posts}/>;

  if(workspace.busy) return <main className="dash-shell" role="status">Loading your workspace…</main>;
  if(workspace.error && !workspace.state.version && !workspace.state.posts.length) return <main className="dash-shell"><p role="alert">{workspace.error}</p><button className="dash-primary" onClick={()=>void workspace.refresh().catch(()=>{})}>Retry</button></main>;

  return <main className="dash-shell">
    <div className={`dashboard ${creating ? "dashboard--compose" : studio ? "dashboard--studio" : calendar ? "dashboard--calendar" : accounts ? "dashboard--accounts" : agents ? "dashboard--agents" : analytics ? "dashboard--analytics" : settings ? "dashboard--settings" : ""}`}>
      <aside className="dash-sidebar">
        <button className="dash-brand" onClick={() => navigate("Dashboard")}><BrandMark/><span>SocialAgent AI</span></button>
        <nav aria-label="Dashboard navigation">{navigation.map(([label, Icon]) => <button key={label} className={view === label ? "is-active" : ""} aria-current={view === label ? "page" : undefined} onClick={() => navigate(label)}><Icon aria-hidden="true"/><span>{label}</span></button>)}</nav>
        <div className="sidebar-robot" aria-hidden="true"><img src={settings ? settingsRobot : analytics ? analyticsRobot : accounts ? accountsRobot : robot} alt="" /></div>{creating && <div className="compose-agent-status"><span>{auto ? "Agent Active" : "Agent Ready"}</span></div>}
        {studio && <div className="studio-agent"><strong>AI Agent</strong><span>{auto ? "Running" : "Ready"}</span><small>Creating · Scheduling · Publishing</small></div>}
        {calendar && <div className="calendar-agent">{auto ? "Agent Active" : "Agent Ready"}</div>}
      </aside>
      <div className="dashboard-main">
        <header className="dashboard-header">
          <div>{accounts && <button className="accounts-crumb" onClick={() => navigate("Dashboard")} aria-label="Back to Dashboard"><span aria-hidden="true">←</span> Accounts</button>}{studio && <div className="studio-crumb"><Home/> / Content Studio</div>}<h1>{studio && <Layers/>}{calendar && <CalendarDays/>}{accounts && <Link2/>}{agents && <Bot/>}{analytics && <BarChart3/>}{history && <History/>}{settings && <Settings/>}{view === "Dashboard" ? `Good Morning, ${name} 👋` : creating ? "Create Post ✨" : studio ? "Content Studio ✨" : calendar ? "Content Calendar" : accounts ? "Accounts Management" : view}</h1><p>{view === "Dashboard" ? "Your AI social media agent is working for you." : creating ? "Write, generate, and publish content across all your social platforms with AI." : studio ? "Create, manage, and organize your social media content with the power of AI." : calendar ? "Plan, schedule, and automate your social media content with AI." : accounts ? "Connect and manage your social media accounts for AI-powered content creation and publishing." : agents ? "Configure agents, run workflows, and review their progress." : analytics ? "Explore activity saved in your workspace" : settings ? "Manage your profile, AI defaults, and workspace controls." : history ? "Review automation runs and their activity." : "SocialAgent AI"}</p></div>
          <div className="dashboard-header__actions">
            {creating ? <div className="compose-agent-mode"><Sparkles/><strong>AI Agent</strong><span>Autonomous</span><button className="dash-toggle" role="switch" aria-label="Autonomous agent" aria-checked={auto} onClick={toggleAuto}><span/></button></div> : studio ? <button className="dash-icon-button" aria-label="Search content" aria-haspopup="dialog" aria-keyshortcuts="Control+k Meta+k" onClick={() => setPanel("studio-search")}><Search size={17}/></button> : !calendar && !agents && !analytics && <button className="dash-icon-button" aria-label="Search" onClick={() => showPanel("search")}><Search size={17}/></button>}
            <button className="dash-icon-button" aria-label="Notifications" onClick={() => showPanel("notifications")}><Bell size={17}/>{preferences.notices.badge && unread && visibleNotices.length > 0 && <i className="notification-dot"/>}</button>
            <button className="dash-avatar" aria-label="Profile" onClick={() => showPanel("profile")}>{preferences.profile.avatar ? <img src={preferences.profile.avatar} alt=""/> : name.slice(0, 1).toUpperCase()}</button>
          </div>
        </header>
        {creating ? <CreatePostPage key={composerDraft?.id ?? "new"} initialDraft={composerDraft} name={displayName} canUsePlatform={canUsePlatform} generateDraft={generateDraft} drafts={posts.filter(post => post.status === "Draft")} connections={connections} toggleConnection={toggleConnection} notify={setFeedback} onSave={upsertPost}/> : studio ? <ContentStudioPage version={workspace.state.version} remove={workspace.remove} posts={posts} assets={workspace.state.assets} saveAssets={items=>workspace.commit(()=>({assets:items})).then(()=>undefined)} generateDraft={generateDraft} approveDraft={async id=>{await send("/workspace/posts/"+id+"/approve");await workspace.refresh();}} upsert={async post => { await upsertPost(post); }} openComposer={launchComposer} notify={setFeedback} search={studioSearch} defaults={preferences}/> : calendar ? <ContentCalendarPage refresh={workspace.refresh} canSchedule={platform => canUsePlatform(platform,"schedule")} posts={posts} savePosts={async items => { await upsertPosts(items); }} openComposer={launchComposer} notify={setFeedback}/> : accounts ? <AccountsPage accounts={socialAccounts} posts={posts} save={saveAccount} remove={id => changeAccounts(items=>items.filter(item=>item.id!==id), "Account profile removed.")} toggle={item => saveAccount({ ...item, enabled: !item.enabled })}/> : agents ? <AiAgentsPage auto={auto} paused={preferences.paused} defaultTone={preferences.writing.tone} toggleAuto={toggleAuto} humanApproval={ruleEnabled("approvals",true)} toggleHumanApproval={()=>toggleRule("approvals")} posts={posts} refreshWorkspace={workspace.refresh} savedAgents={workspace.state.agentSettings} saveAgents={enabled=>workspace.commit(()=>({agentSettings:enabled})).then(()=>undefined)} openStudio={() => navigate("Content Studio")} openComposer={launchComposer} notify={setFeedback}/> : analytics ? <AnalyticsPage/> : settings ? <><SettingsPage preferences={preferences} account={account} accounts={socialAccounts} update={updatePreferences} saveAccount={saveAccount} openAccounts={() => navigate("Accounts")} signOut={logout} notify={setFeedback}/><KnowledgeSettings/><AutomationPanel view="settings"/><AutomationPanel view="rules"/></> : history ? <><AutomationPanel key={"runs-" + historyVersion} view="history" onRemove={setRemoval}/>
          <PublishingStatus key={"deliveries-" + historyVersion} onRemove={setRemoval} titles={Object.fromEntries(posts.map(post => [post.id, post.title]))} refresh={workspace.refresh}/></> : view === "Dashboard" ? <>
          <div className="stats-grid">{stats.map(({ icon: Icon, label, value, detail, color, target }) => <button className={`stat-card stat-card--${color}`} key={label} onClick={() => navigate(target)}><span className="stat-icon"><Icon/></span><span><small>{label}</small><strong>{value}</strong><em>{detail}</em></span></button>)}</div>
          <div className="dashboard-middle">{renderAssistant()}{performance}</div>
          <div className="dashboard-bottom">
            <section className="dash-panel scheduled-panel"><PanelHeading icon={CalendarDays} title="Scheduled Posts"><button className="dash-text-button" onClick={() => navigate("Calendar")}>View Calendar <ArrowRight size={12}/></button></PanelHeading>{renderPosts(scheduled.slice(0, 3), true)}</section>
            <section className="dash-panel accounts-panel"><PanelHeading icon={Link2} title="Connected Accounts"><button className="dash-text-button" onClick={() => navigate("Accounts")}>Manage <ArrowRight size={12}/></button></PanelHeading>{renderAccounts()}</section>
            {renderDistribution()}
          </div>
        </> : <div className="dashboard-detail">
        </div>}
      </div>
      <AmbientWave/>
    </div>
    {feedback && <div className="dash-toast" role="status">{feedback}<button onClick={() => setFeedback("")} aria-label="Dismiss notification"><X size={15}/></button></div>}
    {history && removal && <Modal title={removal.kind === "all" ? "Clear history" : "Delete history entry"} close={() => setRemoval(null)}>
      <p>{removal.kind === "all" ? "Remove all finished runs and publishing results from History?" : "Remove this entry from History?"}</p>
      <p className="dash-empty">This only affects History. Posts, schedules, approvals and delivery records are kept.</p>
      <div className="dash-modal__buttons">
        <button className="dash-text-button" disabled={removing} onClick={() => setRemoval(null)}>Cancel</button>
        <button className="dash-primary" disabled={removing} onClick={() => void deleteHistory()}>
          {removing ? "Removing…" : removal.kind === "all" ? "Clear history" : "Delete entry"}
        </button>
      </div>
    </Modal>}
    {panel === "post" && <Modal title={editing ? "Edit Post" : "Create Post"} close={() => setPanel(null)}><form className="dash-form" onSubmit={savePost}>
      <label>Title<input name="title" defaultValue={editing?.title} maxLength={120} required/></label>
      {editing && <PostImage post={editing} detail/>}
      <label>Content<textarea name="body" defaultValue={editing?.body} rows={3}/></label>
      <label>Platform<select aria-label="Platform" name="platform" defaultValue={editing?.platform ?? "LinkedIn"}>{platforms.map(platform => <option key={platform}>{platform}</option>)}</select></label>
      <label>Publish date<input name="date" type="datetime-local" defaultValue={editing?.date} onInput={event => event.currentTarget.setCustomValidity("")}/></label>
      <label>Status<select aria-label="Status" name="status" defaultValue={editing?.status ?? "Draft"} onChange={event => { const date = event.currentTarget.form?.elements.namedItem("date"); if (date instanceof HTMLInputElement) date.setCustomValidity(""); }}><option>Draft</option><option>Scheduled</option>{editing?.status === "Published" && <option>Published</option>}</select></label>
      <div className="dash-modal__buttons">{editing && <button className="dash-text-button" type="button" onClick={() => removePost(editing.id)}>Remove post</button>}<button className="dash-primary" type="submit">Save Post</button></div>
    </form></Modal>}
    {panel === "assistant" && <Modal title="Ask the AI Assistant" close={() => setPanel(null)}><form className="dash-form" onSubmit={submitAssistant}><label>Your question<input name="question" placeholder="When is my next post?" required/></label><button className="dash-primary" type="submit"><Sparkles size={14}/> Ask</button></form>{assistantReply && <p className="dash-response" role="status">{assistantReply}</p>}<p className="dash-empty">Workspace summaries</p></Modal>}
    {studio && panel === "studio-search" && <Modal title="Search Content Studio" close={() => setPanel(null)}>
      <form className="dash-form" onSubmit={event => {
        event.preventDefault();
        setStudioSearch(String(new FormData(event.currentTarget).get("query")).trim());
        setPanel(null);
      }}>
        <label>Search content, ideas, or drafts<input name="query" type="search" defaultValue={studioSearch} placeholder="Search…" autoFocus/></label>
        <div className="dash-modal__buttons">
          {studioSearch && <button className="dash-text-button" type="button" onClick={() => { setStudioSearch(""); setPanel(null); }}>Clear search</button>}
          <button className="dash-primary" type="submit"><Search size={15}/> Search</button>
        </div>
      </form>
    </Modal>}
    {panel === "search" && <Modal title="Search Dashboard" close={() => setPanel(null)}><label className="dash-form">Search posts or pages<input value={search} onChange={event => setSearch(event.currentTarget.value)} placeholder="Search…" autoFocus/></label><div className="search-results">{search.trim() && <>
      {navigation.filter(([label]) => label.toLowerCase().includes(search.trim().toLowerCase())).map(([label]) => <button key={label} onClick={() => navigate(label)}>{label}<ArrowUpRight size={14}/></button>)}
      {renderPosts(posts.filter(post => post.title.toLowerCase().includes(search.trim().toLowerCase())))}
    </>}</div></Modal>}
    {panel === "notifications" && <Modal title="Notifications" close={() => setPanel(null)}><div className="dash-notifications">{visibleNotices.length ? <>{visibleNotices.map(notice=><p key={notice}><Bell size={16}/> {notice}</p>)}{unread && <button className="dash-primary" onClick={() => void workspace.commit(()=>({unread:false})).catch(error=>setFeedback(errorText(error)))}>Mark as read</button>}</> : <p>You’re all caught up.</p>}</div></Modal>}
    {panel === "profile" && <Modal title="Profile" close={() => setPanel(null)}><div className="dash-notifications"><p><Users size={16}/> {displayName}</p>{account && <p>{account.email}</p>}<button className="dash-primary" onClick={logout}><LogOut size={15}/> {account ? "Sign out" : "Back to sign in"}</button></div></Modal>}
  </main>;
}
