import "fake-indexeddb/auto";
import Dexie from "dexie";
import { setActivePinia, createPinia } from "pinia";

if (typeof globalThis.indexedDB !== "undefined") {
  Dexie.dependencies.indexedDB = globalThis.indexedDB;
}
if (typeof globalThis.IDBKeyRange !== "undefined") {
  Dexie.dependencies.IDBKeyRange = globalThis.IDBKeyRange;
}
import { setCsrf } from "../../api/client";
import { invalidateBm25Cache } from "../bm25";
import {
  closeActiveUserDb,
  DB_NAME_PREFIX,
  getActiveLocalDb,
  setActiveOfflineUserId,
} from "../db";
import { bumpAuthSessionGen, isOnlineRef, markNetworkDegraded } from "../network";
import { pauseSyncMemoryOnly, setSyncCsrf } from "../syncEngine";

const trackedDbNames = new Set<string>();
const originalFetch = globalThis.fetch;

export function trackTestUserId(userId: number): void {
  trackedDbNames.add(`${DB_NAME_PREFIX}${userId}`);
}

export function setNavigatorOnline(online: boolean, emitEvent = false): void {
  Object.defineProperty(navigator, "onLine", {
    configurable: true,
    get: () => online,
  });
  isOnlineRef.value = online;
  if (emitEvent && typeof window !== "undefined") {
    window.dispatchEvent(new Event(online ? "online" : "offline"));
  }
}

export function freshTestPinia() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return pinia;
}

export async function cleanupOfflineTestEnv(extraUserIds: number[] = []): Promise<void> {
  bumpAuthSessionGen();
  pauseSyncMemoryOnly();
  const active = getActiveLocalDb();
  if (active) {
    trackedDbNames.add(active.name);
  }
  await closeActiveUserDb();
  setActiveOfflineUserId(null);
  invalidateBm25Cache();

  for (const uid of extraUserIds) {
    trackedDbNames.add(`${DB_NAME_PREFIX}${uid}`);
  }
  for (const name of trackedDbNames) {
    try {
      await Dexie.delete(name);
    } catch {
      /* ignore missing DB */
    }
  }
  trackedDbNames.clear();

  try {
    localStorage.clear();
  } catch {
    /* ignore */
  }
  markNetworkDegraded(false);
  setNavigatorOnline(true, false);
  setCsrf("");
  setSyncCsrf("");
  globalThis.fetch = originalFetch;
}
