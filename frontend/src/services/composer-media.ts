import { request, type Workspace } from "./api";
import type { ComposerMedia } from "@/store/dashboard-data";

export function addMedia(file:File) {
  return request<ComposerMedia & {size:number}>("/media?name="+encodeURIComponent(file.name), {
    method:"POST", headers:{"Content-Type":file.type}, body:file,
  });
}

export async function getMedia(id:string) {
  const response=await fetch("/api/v1/media/"+encodeURIComponent(id),{credentials:"same-origin"});
  return response.ok ? response.blob() : undefined;
}

export async function getStudioAssets() {
  return (await request<Workspace>("/workspace")).assets;
}
