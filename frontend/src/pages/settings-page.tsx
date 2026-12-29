import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type ReactNode } from "react";
import { AlertTriangle, Bell, CalendarDays, Camera, Check, ChevronRight, Cpu, KeyRound, Laptop, Layers, LockKeyhole, Mail, Pause, Pencil, Play, Plus, RotateCcw, Settings2, ShieldCheck, UserRound, X, Zap } from "lucide-react";
import { ChannelBadge } from "./create-post-page";
import type { SocialAccount } from "./accounts-page";
import { changeCurrentPassword, rotateRecoveryCode } from "@/services/demo-auth";
import { platforms, type Platform } from "@/store/dashboard-data";
import { ruleActions, writingModels, writingTones, type AutomationRule, type NoticeKind, type Preferences, type RuleAction } from "@/store/settings-data";
import chip from "@/assets/settings-ai-chip.png";
import "./settings-page.css";

type Dialog = { kind:"rule"; rule?:AutomationRule } | { kind:"permissions"; platform:Platform } | { kind:"password" | "recovery" | "session" | "pause" | "tag" };
type Account = { firstName:string; lastName:string; email:string };
const permissionLabels = { post:"Publish posts", schedule:"Schedule posts", analytics:"View analytics" };
const permissions = Object.keys(permissionLabels) as (keyof typeof permissionLabels)[];
const notices = [
  { key:"badge",label:"Unread notification badge",icon:Bell },
  { key:"scheduled",label:"Scheduled post reminders",icon:CalendarDays },
  { key:"approvals",label:"Draft approval requests",icon:Check },
  { key:"accounts",label:"Account activity alerts",icon:AlertTriangle },
] as const;

function SettingPanel({ icon:Icon, title, children, action, className="" }: {
  icon:typeof Bell; title:string; children:ReactNode; action?:ReactNode; className?:string;
}) {
  return <section className={"preferences-panel " + className}><header><h2><span><Icon/></span>{title}</h2>{action}</header>{children}</section>;
}

function SettingSwitch({ label, value, change }: {label:string; value:boolean; change:()=>void}) {
  return <button className="preferences-switch" role="switch" aria-label={label} aria-checked={value} onClick={change}><span/></button>;
}

function SettingsDialog({ title, close, children }: {title:string; close:()=>void; children:ReactNode}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return <dialog ref={ref} className="dash-modal prefs-dialog" aria-label={title} onClose={close}><header><h2>{title}</h2><button className="dash-icon-button" onClick={close} aria-label="Close dialog"><X/></button></header>{children}</dialog>;
}

function SecurityForm({ mode, done }: {mode:"password"|"recovery"; done:()=>void}) {
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const [code,setCode] = useState("");
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const current = String(fields.get("current"));
    const next = String(fields.get("next"));
    if (mode==="password" && next!==fields.get("confirm")) { setError("The new passwords must match."); return; }
    setBusy(true); setError("");
    try {
      if(mode==="password") { await changeCurrentPassword(current,next); done(); }
      else setCode(await rotateRecoveryCode(current));
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Unable to update your account."); }
    finally { setBusy(false); }
  }
  if(code) return <div className="dash-form prefs-recovery"><p>Copy this new recovery code before closing. The previous code has been replaced.</p><code>{code}</code><button className="dash-primary" onClick={done}>Done</button></div>;
  return <form className="dash-form" onSubmit={submit} onChange={()=>setError("")}>
    {mode==="recovery" && <p>Generate a new recovery code for this account.</p>}
    <label>Current password<input type="password" name="current" required autoComplete="current-password"/></label>
    {mode==="password" && <><label>New password<input type="password" name="next" minLength={8} required autoComplete="new-password"/></label><label>Confirm new password<input type="password" name="confirm" minLength={8} required autoComplete="new-password"/></label></>}
    {error && <p role="alert">{error}</p>}
    <button className="dash-primary" type="submit" disabled={busy}>{busy ? "Saving…" : mode==="password" ? "Update password" : "Generate recovery code"}</button>
  </form>;
}

function PermissionForm({ profiles, save }: { profiles:SocialAccount[]; save:(profile:SocialAccount)=>void }) {
  const [id,setId] = useState(profiles[0].id);
  const profile = profiles.find(item=>item.id===id) ?? profiles[0];
  function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    save({...profile,permissions:{post:values.has("post"),schedule:values.has("schedule"),analytics:values.has("analytics")}});
  }
  return <form className="dash-form" onSubmit={submit}>
    <label>Account<select value={profile.id} onChange={event=>setId(event.target.value)}>{profiles.map(item=><option key={item.id} value={item.id}>{item.username}</option>)}</select></label>
    <fieldset key={profile.id} className="prefs-permission-fields"><legend>Permissions</legend>{permissions.map(key=><label key={key}><input type="checkbox" name={key} defaultChecked={profile.permissions[key]}/>{permissionLabels[key]}</label>)}</fieldset>
    <button className="dash-primary" type="submit">Save permissions</button>
  </form>;
}

export function SettingsPage({ preferences, account, accounts, update, saveAccount, openAccounts, signOut, notify }: {
  preferences:Preferences; account:Account|null; accounts:SocialAccount[];
  update:(next:Preferences)=>Promise<boolean>; saveAccount:(account:SocialAccount)=>Promise<boolean>; openAccounts:()=>void; signOut:()=>void; notify:(message:string)=>void;
}) {
  const [dialog,setDialog] = useState<Dialog|null>(null);
  const [error,setError] = useState("");
  const [profile,setProfile] = useState(() => ({
    ...preferences.profile,
    name:preferences.profile.name || (account ? account.firstName+" "+account.lastName : "Tabish"),
    email:preferences.profile.email || account?.email || "",
  }));
  const [writing,setWriting] = useState(preferences.writing);
  const picker = useRef<HTMLInputElement>(null);
  const initials=profile.name.trim().split(/\s+/).filter(Boolean).slice(0,2).map(word=>word[0].toUpperCase()).join("") || "SA";
  const close=()=>{setDialog(null);setError("");};
  const open=(next:Dialog)=>{setError("");setDialog(next);};
  async function save(next:Preferences, message:string) {
    if(!await update(next)) return false;
    notify(message);
    return true;
  }

  async function uploadAvatar(event:ChangeEvent<HTMLInputElement>) {
    const file=event.target.files?.[0];
    event.target.value="";
    if(!file) return;
    if(!["image/jpeg","image/png","image/webp"].includes(file.type) || file.size>256*1024) {
      notify("Choose a PNG, JPEG, or WebP image up to 256 KB.");
      return;
    }
    const reader = new FileReader();
    reader.onload=async()=>{
      const avatar=String(reader.result);
      try {
        const image=new Image();
        image.src=avatar;
        await image.decode();
        setProfile(previous=>({...previous,avatar}));
        notify("Profile photo selected. Save the profile to apply it.");
      } catch { notify("This image could not be opened."); }
    };
    reader.onerror=()=>notify("This image could not be opened.");
    reader.readAsDataURL(file);
  }

  async function saveRule(event:FormEvent<HTMLFormElement>, previous?:AutomationRule) {
    event.preventDefault();
    const values=new FormData(event.currentTarget);
    const label=String(values.get("label")).trim();
    const action=String(values.get("action")) as RuleAction;
    if(!label || !(action in ruleActions)) {setError("Enter a rule name and choose an action.");return;}
    if(preferences.rules.some(rule=>rule.id!==previous?.id && rule.action===action)) {setError("There is already a rule for this action.");return;}
    const rule={id:previous?.id ?? crypto.randomUUID(), label,action,enabled:previous?.enabled ?? true};
    const rules=previous ? preferences.rules.map(item=>item.id===previous.id?rule:item) : [...preferences.rules,rule];
    if(await save({...preferences,rules},"Automation rule saved.")) close();
  }

  function toggleNotice(key:NoticeKind|"badge") {
    save({...preferences,notices:{...preferences.notices,[key]:!preferences.notices[key]}},"Notification preferences updated.");
  }

  const activeProfiles=dialog?.kind==="permissions" ? accounts.filter(item=>item.platform===dialog.platform) : [];
  const titles={rule:"Automation rule",permissions:"Connected account permissions",password:"Change password",recovery:"Recovery code",session:"Current session",pause:"Pause automation",tag:"Add writing preference"} as const;
  return <div className="preferences-page">
    <div className="preferences-column">
      <SettingPanel icon={UserRound} title="Profile Preferences">
        <form className="prefs-profile" onSubmit={event=>{
          event.preventDefault();
          if(!profile.name.trim()){notify("Enter a display name.");return;}
          save({...preferences,profile:{...profile,name:profile.name.trim(),email:profile.email.trim()}},"Profile saved.");
        }}>
          <div className="prefs-photo">{profile.avatar ? <img src={profile.avatar} alt=""/> : <span aria-hidden="true">{initials}</span>}<button type="button" aria-label="Choose profile photo" title="Choose profile photo" onClick={()=>picker.current?.click()}><Camera/></button><input ref={picker} type="file" accept="image/png,image/jpeg,image/webp" onChange={uploadAvatar} hidden/></div>
          <div className="prefs-profile-fields">
            <label><UserRound/><span className="sr-only">Display name</span><input value={profile.name} onChange={event=>setProfile({...profile,name:event.target.value})} maxLength={64} required placeholder="Display name"/></label>
            <label><Mail/><span className="sr-only">Contact email</span><input value={profile.email} onChange={event=>setProfile({...profile,email:event.target.value})} type="email" maxLength={254} placeholder="Contact email (optional)"/></label>
            <button className="prefs-small-button" type="submit">Save profile</button>
          </div>
        </form>
      </SettingPanel>
      <SettingPanel icon={Pencil} title="Writing Style & Personal Preferences">
        <form className="prefs-writing" onSubmit={event=>{
          event.preventDefault();
          save({...preferences,writing:{...writing,guidance:writing.guidance.trim(),tags:preferences.writing.tags}},"Writing preferences saved.");
        }}>
          <textarea aria-label="Writing guidance" placeholder="Describe the voice, audience, or style you prefer…" maxLength={600} rows={2} value={writing.guidance} onChange={event=>setWriting({...writing,guidance:event.target.value})}/>
          <div className="prefs-writing-actions"><select aria-label="Default writing tone" value={writing.tone} onChange={event=>setWriting({...writing,tone:event.target.value as Preferences["writing"]["tone"]})}>{writingTones.map(tone=><option key={tone}>{tone}</option>)}</select><button className="prefs-small-button" type="submit">Save style</button></div>
          <div className="prefs-tags">{preferences.writing.tags.map(tag=><button key={tag} type="button" aria-label={"Remove "+tag+" writing preference"} onClick={()=>save({...preferences,writing:{...preferences.writing,tags:preferences.writing.tags.filter(item=>item!==tag)}},"Writing preference removed.")}>{tag}<X/></button>)}<button type="button" aria-label="Add writing preference" onClick={()=>open({kind:"tag"})}><Plus/></button></div>
        </form>
      </SettingPanel>
      <SettingPanel icon={Bell} title="Notification Controls">
        <div className="prefs-list">{notices.map(({key,label,icon:Icon})=><div className="prefs-row" key={key}><Icon/><span>{label}</span><SettingSwitch label={label} value={preferences.notices[key]} change={()=>toggleNotice(key)}/></div>)}</div>
      </SettingPanel>
      <SettingPanel icon={LockKeyhole} title="Security Settings">
        <div className="prefs-list">{([[KeyRound,"Change password","password"],[ShieldCheck,"Recovery code","recovery"],[Laptop,"Current session","session"]] as const).map(([Icon,label,kind])=><button key={kind} className="prefs-row" onClick={()=>open({kind})}><Icon/><span>{label}</span><ChevronRight/></button>)}</div>
      </SettingPanel>
    </div>
    <div className="preferences-column">
      <SettingPanel icon={Cpu} title="AI Model Configuration" className="prefs-model">
        <div className="prefs-model-content"><div>
          <label className="prefs-model-picker"><Settings2/><span className="sr-only">Default AI model</span><select value={preferences.model.name} onChange={event=>save({...preferences,model:{...preferences.model,name:event.target.value as Preferences["model"]["name"]}},"Default model updated.")}>{writingModels.map(model=><option key={model}>{model}</option>)}</select></label>
          <div className="prefs-temperature"><span><label htmlFor="settings-temperature">Temperature</label><output htmlFor="settings-temperature">{preferences.model.temperature.toFixed(1)}</output></span><input id="settings-temperature" type="range" min="0" max="1" step=".1" value={preferences.model.temperature} onChange={event=>update({...preferences,model:{...preferences.model,temperature:Number(event.target.value)}})}/></div>
          <small>Workspace configuration</small>
        </div><div className="prefs-chip"><img src={chip} alt=""/></div></div>
      </SettingPanel>
      <SettingPanel icon={Zap} title="Automation Rules" action={<button className="prefs-icon-button" aria-label="Add automation rule" title="Add automation rule" onClick={()=>open({kind:"rule"})}><Plus/></button>}>
        <div className="prefs-list">{preferences.rules.map(rule=><div className="prefs-row" key={rule.id}><button className="prefs-rule-label" aria-label={"Edit rule "+rule.label} onClick={()=>open({kind:"rule",rule})}>{rule.action==="autonomous" ? <RotateCcw/> : rule.action==="approvals" ? <Layers/> : <CalendarDays/>}<span>{rule.label}</span></button><SettingSwitch label={rule.label} value={rule.enabled} change={()=>save({...preferences,rules:preferences.rules.map(item=>item.id===rule.id?{...item,enabled:!item.enabled}:item)},"Automation rule updated.")}/></div>)}
        {!preferences.rules.length && <p className="prefs-empty">No rules configured.</p>}</div>
      </SettingPanel>
      <SettingPanel icon={ShieldCheck} title="Connected Account Permissions">
        <div className="prefs-list">{platforms.map(platform=>{
          const profiles=accounts.filter(item=>item.platform===platform);
          return <button className="prefs-row" key={platform} onClick={()=>open({kind:"permissions",platform})} aria-label={"Manage "+platform+" permissions"}><ChannelBadge channel={platform}/><span>{platform}</span><small>{profiles.filter(item=>item.enabled).length} connected</small><ShieldCheck/><Settings2/></button>;
        })}</div>
      </SettingPanel>
      <section className="prefs-emergency">
        <span className="prefs-emergency-icon"><AlertTriangle/></span><div><h2>Emergency Automation Pause</h2><p>{preferences.paused ? "Agent workflows are paused." : "Pause agent workflows across the app."}</p></div>
        <button className="prefs-emergency-button" aria-label={preferences.paused?"Resume automation":"Pause automation"} title={preferences.paused?"Resume automation":"Pause automation"} onClick={()=>{
          if(preferences.paused) save({...preferences,paused:false},"Automation resumed.");
          else open({kind:"pause"});
        }}>{preferences.paused?<Play/>:<Pause/>}</button>
      </section>
    </div>
    {dialog && <SettingsDialog title={titles[dialog.kind]} close={close}>
      {dialog.kind==="rule" && <form className="dash-form" onSubmit={event=>saveRule(event,dialog.rule)} onChange={()=>setError("")}>
        <label>Rule name<input name="label" required maxLength={60} defaultValue={dialog.rule?.label}/></label>
        <label>Action<select name="action" defaultValue={dialog.rule?.action ?? Object.keys(ruleActions).find(action=>!preferences.rules.some(rule=>rule.action===action))}>{Object.entries(ruleActions).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
        {error && <p role="alert">{error}</p>}
        <div className="dash-modal__buttons">{dialog.rule && <button type="button" className="dash-text-button" onClick={async ()=>{if(await save({...preferences,rules:preferences.rules.filter(item=>item.id!==dialog.rule?.id)},"Automation rule removed.")) close();}}>Remove rule</button>}<button type="submit" className="dash-primary">Save rule</button></div>
      </form>}
      {dialog.kind==="permissions" && (activeProfiles.length ? <PermissionForm profiles={activeProfiles} save={async profile=>{if(await saveAccount(profile))close();}}/> : <div className="dash-form"><p>No profiles are registered for {dialog.platform}.</p><button className="dash-primary" onClick={openAccounts}>Open Accounts</button></div>)}
      {(dialog.kind==="password"||dialog.kind==="recovery") && (account ? <SecurityForm mode={dialog.kind} done={()=>{notify(dialog.kind==="password"?"Password updated.":"Recovery code updated.");close();}}/> : <div className="dash-form"><p>Sign in to manage your account credentials.</p><button className="dash-primary" onClick={signOut}>Go to sign in</button></div>)}
      {dialog.kind==="session" && <div className="dash-form"><p>{account ? "Signed in as "+account.email : "You’re using the browser preview."}</p><button className="dash-primary" onClick={signOut}>{account?"Sign out":"Go to sign in"}</button></div>}
      {dialog.kind==="pause" && <div className="dash-form"><p>Pause automated and manual AI agent runs until you resume automation. You can still edit and schedule posts manually.</p><div className="dash-modal__buttons"><button className="dash-text-button" onClick={close}>Cancel</button><button className="dash-primary" onClick={async ()=>{if(await save({...preferences,paused:true},"Automation paused."))close();}}>Confirm pause</button></div></div>}
      {dialog.kind==="tag" && <form className="dash-form" onSubmit={async event=>{
        event.preventDefault();
        const tag=String(new FormData(event.currentTarget).get("tag")).trim();
        if(!tag || preferences.writing.tags.some(item=>item.toLowerCase()===tag.toLowerCase()) || preferences.writing.tags.length>=8) {setError("Enter a unique preference. You can save up to eight.");return;}
        if(await save({...preferences,writing:{...preferences.writing,tags:[...preferences.writing.tags,tag]}},"Writing preference added."))close();
      }}><label>Preference<input name="tag" required maxLength={24} placeholder="e.g. Use short sentences"/></label>{error && <p role="alert">{error}</p>}<button className="dash-primary" type="submit">Add preference</button></form>}
    </SettingsDialog>}
  </div>;
}
