import { openDB } from 'idb';

const DB_NAME = 'decpki';
const DB_VERSION = 2;  // v2 adds the 'devices' store (feature 011)

// In-memory fallback for private browsing / unsupported environments
const memStore = new Map();
let useMemory = false;

async function getDb() {
  if (useMemory) return null;
  try {
    return await openDB(DB_NAME, DB_VERSION, {
      upgrade(db) {
        if (!db.objectStoreNames.contains('bundles')) db.createObjectStore('bundles');
        if (!db.objectStoreNames.contains('meta')) db.createObjectStore('meta');
        // 'devices' holds the non-extractable device CryptoKey handle (feature 011).
        if (!db.objectStoreNames.contains('devices')) db.createObjectStore('devices');
      },
    });
  } catch (e) {
    // Private browsing or storage not available
    useMemory = true;
    return null;
  }
}

export async function saveBundle(bundle) {
  const db = await getDb();
  if (!db) { memStore.set('bundle:current', bundle); return; }
  await db.put('bundles', bundle, 'current');
}

export async function loadBundle() {
  const db = await getDb();
  if (!db) return memStore.get('bundle:current') ?? null;
  return (await db.get('bundles', 'current')) ?? null;
}

export async function saveSyncState(state) {
  const db = await getDb();
  if (!db) { memStore.set('meta:sync', state); return; }
  await db.put('meta', state, 'sync');
}

export async function loadSyncState() {
  const db = await getDb();
  if (!db) return memStore.get('meta:sync') ?? null;
  return (await db.get('meta', 'sync')) ?? null;
}

// Device key handle (feature 011). The CryptoKey is stored as-is: IndexedDB
// structured-clones it without ever exposing the non-extractable private bytes.
export async function saveDeviceKey(entry) {
  const db = await getDb();
  if (!db) { memStore.set('devices:current', entry); return; }
  await db.put('devices', entry, 'current');
}

export async function loadDeviceKey() {
  const db = await getDb();
  if (!db) return memStore.get('devices:current') ?? null;
  return (await db.get('devices', 'current')) ?? null;
}
