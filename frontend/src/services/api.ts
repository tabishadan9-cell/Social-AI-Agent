import type { SocialAccount } from "@/pages/accounts-page";
import type { Post } from "@/store/dashboard-data";
import type { Preferences } from "@/store/settings-data";
import type { StudioAsset } from "@/store/studio-data";

export type User = { id:string; firstName:string; lastName:string; email:string };
export type Stage = "research"|"writing"|"images"|"review"|"scheduling"|"analytics";
export type Brief = { goal:string; platform?:"linkedin"|"facebook"|"instagram"|"x"; stages:Stage[]; instructions?:string[]; source_material?:string[]; writing?:{ tone?:"professional"|"educational"|"conversational"; count?:number; variations?:number } };
export type Task = { stage:Stage; status:"pending"|"succeeded"|"failed"|"blocked"; detail?:string; attempts:{status:string;detail:string}[] };
export type Run = { id:string; status:string; control:string; brief:Brief; has_saved_draft?:boolean;
  progress:{ stage:Stage|null; tasks:Task[] }; result?:{ termination_reason:string; tasks:(Task & {output?: { report?: { posts:{status:string;total:number;feedback:string;issues:{feedback:string}[]}[] }; research?:{summary:string;gaps?:string[];topics:{title:string;angle:string}[]}; attached?:{source_url:string;license_url:string;license:string;author:string|null}[]; unavailable?:{reason:string}[] }})[] } };
export type Workspace = { version:number; posts:Post[]; accounts:SocialAccount[]; preferences:Preferences|null; assets:StudioAsset[];
  agentSettings: Record<string,boolean>|null; accountNotice:string; unread:boolean };
export type StudioRemoval = { version:number; kind:"draft"|"approval"|"media"; ids:string[] };
export type WorkspacePatch = Partial<Omit<Workspace,"version">>;

export class ApiError extends Error {
  constructor(message:string, readonly status:number) { super(message); }
}

export async function request<T>(path:string, init?:RequestInit):Promise<T> {
  let response:Response;
  try {
    response = await fetch("/api/v1"+path, { ...init, credentials:"same-origin", cache:"no-store" });
  } catch {
    if (init?.signal?.aborted) throw new DOMException("Request canceled", "AbortError");
    throw new ApiError("The backend could not be reached.", 0);
  }
  if (!response.ok) {
    const payload = await response.json().catch(()=>null);
    throw new ApiError(typeof payload?.detail==="string" ? payload.detail : "The server could not complete the request.",response.status);
  }
  return response.json() as Promise<T>;
}
export function send<T>(path:string, body?:unknown, method="POST") {
  return request<T>(path, {method, headers:{"Content-Type":"application/json"}, body:body===undefined?undefined:JSON.stringify(body)});
}
export const errorText = (error:unknown) => error instanceof Error ? error.message : "Something went wrong.";
export const activeRun = (run:Run|null) => Boolean(run && ["queued","running","waiting"].includes(run.status));
export const platformSlug = (platform:string):Brief["platform"] =>
  platform==="Facebook" ? "facebook" : platform==="Instagram" ? "instagram" : platform==="X (Twitter)" || platform==="X" ? "x" : "linkedin";

export async function startRun(brief:Brief, automatic=true) {
  return send<Run>("/workflows", {brief, automatic});
}
export async function waitForRun(id:string):Promise<Run> {
  const deadline=Date.now()+12*60_000;
  while(Date.now()<deadline) {
    const run=await request<Run>("/workflows/"+id);
    if(!activeRun(run)) return run;
    await new Promise<void>(resolve=>window.setTimeout(resolve,1200));
  }
  throw new Error("The workflow is still running. Track its progress in AI Agents.");
}
