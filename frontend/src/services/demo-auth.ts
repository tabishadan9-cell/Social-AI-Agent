import { request, send, type User } from "./api";

export async function currentAccount() {
  return (await request<{account:User|null}>("/auth/session")).account;
}

export function register(firstName:string,lastName:string,email:string,password:string) {
  return send<{account:User; recoveryCode:string}>("/auth/register",{firstName,lastName,email,password});
}

export function signIn(email:string,password:string,remember:boolean) {
  return send<User>("/auth/login",{email,password,remember});
}

export async function resetPassword(email:string,recoveryCode:string,password:string) {
  await send("/auth/reset",{email,recoveryCode,password});
}

export async function changeCurrentPassword(current:string,password:string) {
  await send("/auth/credentials",{current,password});
}

export async function rotateRecoveryCode(current:string) {
  const result=await send<{recoveryCode:string}>("/auth/credentials",{current});
  return result.recoveryCode;
}

export async function signOut() {
  await send("/auth/logout");
}
