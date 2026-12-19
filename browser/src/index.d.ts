export interface ClientConfig {
  bundleEndpoint: string;
  swPath?: string;
  swScope?: string;
  /**
   * Pinned validator public keys (hex). When set, only bundle signatures from
   * these keys count toward the quorum threshold; when omitted, the keys
   * embedded in the bundle are trusted.
   */
  trustedValidatorKeys?: string[];
  /**
   * Minimum number of valid validator signatures a bundle needs, whatever its
   * own threshold says: the quorum required is max(bundle.threshold, minQuorum).
   * Defaults to 1. Set it to the real validator quorum.
   */
  minQuorum?: number;
}

export type Outcome =
  | 'VALID'
  | 'NOT_FOUND'
  | 'EXPIRED'
  | 'TAMPERED'
  | 'QUORUM_FAILURE'
  | 'NO_BUNDLE'
  | 'UNSUPPORTED';

export interface VerificationResult {
  outcome: Outcome;
  did: string;
  bundleExpiresAt: number | null;
  message: string;
}

export interface BundleSyncState {
  lastSync: number | null;
  status: 'idle' | 'syncing' | 'failed';
  endpointUrl: string;
  lastError: string | null;
  lastBundleExpiresAt?: number;
  trustedValidatorKeys?: string[] | null;
  minQuorum?: number;
}

export declare class UnsupportedBrowserError extends Error {
  constructor(message?: string);
}

export declare class BundleValidationError extends Error {
  reason: string;
  constructor(reason: string, message?: string);
}

export declare class DecPKIClient {
  onBundleUpdated: ((event: { expiresAt: number }) => void) | null;

  constructor(config: ClientConfig);

  init(): Promise<void>;
  verify(did: string): Promise<VerificationResult>;
  getSyncState(): Promise<BundleSyncState | null>;
  requestSync(): Promise<void>;
  destroy(): void;
}

// ── Device identity & device-bound sessions (feature 011) ──────────────────────

export type DeviceKeyKind = 'software' | 'webauthn';
export type DeviceProofPurpose = 'login' | 'refresh' | 'action';

export interface DeviceProof {
  device_did: string;
  challenge: string;
  kind: 'sig' | 'webauthn';
  payload: Record<string, string>;
}

export interface DeviceEnrolResult {
  requestId: string;
  deviceDid: string;
  keyKind: DeviceKeyKind;
  hardwareBound: boolean;
}

export declare class DeviceError extends Error {}

export declare class DecPKIDevice {
  constructor(config: { bffBaseUrl: string });
  readonly deviceDid: string | null;
  readonly kind: DeviceKeyKind | null;

  /** Enroll this device; kind 'software' (silent) or 'hardware' (platform authenticator). */
  enroll(opts?: { kind?: 'software' | 'hardware' }): Promise<DeviceEnrolResult>;
  /** Restore a previously enrolled device key from storage. */
  load(): Promise<boolean>;
  /** Produce a proof-of-possession for the given purpose. */
  proveFor(purpose: DeviceProofPurpose): Promise<DeviceProof>;
}
