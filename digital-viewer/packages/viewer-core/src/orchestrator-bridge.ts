/**
 * Orchestrator Bridge — Viewer Side
 *
 * Manages the communication channel from the viewer window
 * back to the Starling orchestrator via postMessage.
 *
 * Responsibilities:
 * - Listen for orchestrator messages with origin validation
 * - Handle init, token refresh, case change, logout, heartbeat
 * - Send ready, case-loaded, error, and audit events back
 * - Confirm a case change once the previous case is gone (SYS-BRG-011)
 * - Detect orchestrator gone (heartbeat timeout) → warnings
 * - Find the orchestrator again after its page was reloaded (SYS-BRG-005)
 * - Keep audit events until the orchestrator confirms that they are stored (SYS-BRG-013)
 *
 * Usage:
 *   const bridge = new OrchestratorBridge();
 *   bridge.onInit((payload) => { ... });
 *   bridge.onTokenRefresh((token) => { ... });
 *   bridge.onCaseChange((caseId, accession) => { ... });
 *   bridge.onLogout(() => { ... });
 *   bridge.initialize(); // Start listening
 */

import {
	VIEWER_CHANNEL,
	type OrchestratorMessage,
	type ViewerMessage,
	type InitPayload,
	type ReconnectPayload,
	type ViewerAuditEvent,
	type ViewerHelloPayload,
} from './types/orchestrator-messages';

export type BridgeState = 'waiting' | 'connected' | 'disconnected' | 'lost' | 'ended';

/** Unconfirmed audit events are sent again after this time */
const AUDIT_RESEND_MS = 30000;
/** Browsers accept 64 KB from a page that is closing; an event takes about 300 bytes */
const AUDIT_CLOSING_MAX = 150;

/** A random UUID. `crypto.randomUUID` is missing on pages served without HTTPS. */
function newEventId(): string {
	if (crypto.randomUUID) return crypto.randomUUID();
	const b = crypto.getRandomValues(new Uint8Array(16));
	b[6] = (b[6] & 0x0f) | 0x40;
	b[8] = (b[8] & 0x3f) | 0x80;
	const hex = Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
	return hex.replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, '$1-$2-$3-$4-$5');
}

type CaseChangeHandler = (caseId: string, accession: string) => unknown;

export class OrchestratorBridge {
	private orchestratorOrigin: string | null = null;
	private state: BridgeState = 'waiting';

	// Heartbeat tracking
	private lastHeartbeat: number = 0;
	private heartbeatCheckInterval: ReturnType<typeof setInterval> | null = null;
	private readonly HEARTBEAT_TIMEOUT_MS = 15000; // 15 seconds
	private readonly HEARTBEAT_LOST_MS = 60000; // 60 seconds → lasting warning

	/** What this viewer shows and for whom, from init and case changes. Null until init. */
	private context: Omit<ViewerHelloPayload, 'protocolVersion'> | null = null;
	/** The orchestrator named another case: keep saying hello until it agrees */
	private caseDisputed = false;
	private channel: BroadcastChannel | null = null;

	/** Set if the orchestrator confirms audit events */
	private auditEndpoint: string | null = null;
	/** Audit events not confirmed yet, in memory only (SYS-BRG-008) */
	private unconfirmed: Map<string, ViewerAuditEvent> = new Map();
	private lastAuditSend = 0;
	private readonly pageHideHandler = () => this.deliverUnconfirmed();

	// Message handler
	private messageHandler: ((event: MessageEvent) => void) | null = null;

	// Event callbacks
	private initHandlers: Set<(payload: InitPayload) => void> = new Set();
	private tokenRefreshHandlers: Set<(token: string) => void> = new Set();
	private caseChangeHandlers: Set<CaseChangeHandler> = new Set();
	private logoutHandlers: Set<() => void> = new Set();
	private stateChangeHandlers: Set<(state: BridgeState) => void> = new Set();
	private focusHandlers: Set<(state: 'active' | 'blurred') => void> = new Set();

	/** Start listening for orchestrator messages and announce readiness */
	initialize(): void {
		this.messageHandler = (event: MessageEvent) => this.handleMessage(event);
		window.addEventListener('message', this.messageHandler);

		window.addEventListener('pagehide', this.pageHideHandler);

		// A reloaded orchestrator asks here. An event also arrives promptly when
		// this window is covered and the browser has slowed its timers.
		if (typeof BroadcastChannel !== 'undefined') {
			this.channel = new BroadcastChannel(VIEWER_CHANNEL);
			this.channel.onmessage = (event) => {
				if (event.data?.type === 'orchestrator:looking') this.sayHello();
			};
		}

		// Announce readiness to the parent/opener window
		this.sendToOrchestrator({ type: 'viewer:ready', payload: {} });
	}

	/** Register callback for init message */
	onInit(handler: (payload: InitPayload) => void): () => void {
		this.initHandlers.add(handler);
		return () => this.initHandlers.delete(handler);
	}

	/** Register callback for token refresh */
	onTokenRefresh(handler: (token: string) => void): () => void {
		this.tokenRefreshHandlers.add(handler);
		return () => this.tokenRefreshHandlers.delete(handler);
	}

	/**
	 * Register callback for case change. Return once nothing of the previous case
	 * is on screen: the switch is then confirmed to the orchestrator (SYS-BRG-011).
	 */
	onCaseChange(handler: CaseChangeHandler): () => void {
		this.caseChangeHandlers.add(handler);
		return () => this.caseChangeHandlers.delete(handler);
	}

	/** Register callback for logout */
	onLogout(handler: () => void): () => void {
		this.logoutHandlers.add(handler);
		return () => this.logoutHandlers.delete(handler);
	}

	/** Register callback for state changes */
	onStateChange(handler: (state: BridgeState) => void): () => void {
		this.stateChangeHandlers.add(handler);
		return () => this.stateChangeHandlers.delete(handler);
	}

	/** Register callback for focus state changes */
	onFocus(handler: (state: 'active' | 'blurred') => void): () => void {
		this.focusHandlers.add(handler);
		return () => this.focusHandlers.delete(handler);
	}

	/** Tell the orchestrator which case is loaded, also after a change made in the viewer (SYS-BRG-012) */
	sendCaseLoaded(caseId: string, slideCount: number): void {
		if (this.context) {
			// A case found with the viewer's own search comes without an accession; it is the case ID
			const accession = this.context.caseId === caseId ? this.context.accession : caseId;
			this.context = { ...this.context, caseId, accession, slideCount };
		}
		this.sendToOrchestrator({
			type: 'viewer:case-loaded',
			payload: { caseId, slideCount },
		});
	}

	/** Send error to orchestrator */
	sendError(code: string, message: string): void {
		this.sendToOrchestrator({
			type: 'viewer:error',
			payload: { code, message },
		});
	}

	/** Send audit event to orchestrator (proxied to backend). It is kept until confirmed. */
	sendAuditEvent(event: ViewerAuditEvent): void {
		const eventId = event.eventId ?? newEventId();
		const payload = { ...event, eventId };
		if (this.auditEndpoint) {
			if (this.unconfirmed.size === 0) this.lastAuditSend = Date.now();
			this.unconfirmed.set(eventId, payload);
		}
		this.sendToOrchestrator({ type: 'viewer:audit-event', payload });
	}

	/** Get current bridge state */
	getState(): BridgeState {
		return this.state;
	}

	/** Clean up all resources */
	destroy(): void {
		if (this.messageHandler) {
			window.removeEventListener('message', this.messageHandler);
			this.messageHandler = null;
		}
		window.removeEventListener('pagehide', this.pageHideHandler);
		this.channel?.close();
		this.channel = null;
		this.stopHeartbeatCheck();
		this.initHandlers.clear();
		this.tokenRefreshHandlers.clear();
		this.caseChangeHandlers.clear();
		this.logoutHandlers.clear();
		this.stateChangeHandlers.clear();
		this.focusHandlers.clear();
	}

	// ============ Private Methods ============

	private setState(state: BridgeState): void {
		if (this.state === state) return;
		this.state = state;
		for (const handler of this.stateChangeHandlers) {
			handler(state);
		}
	}

	private sendToOrchestrator(message: ViewerMessage): void {
		const target = window.opener;
		if (!target) return;

		try {
			target.postMessage(message, this.orchestratorOrigin || '*');
		} catch (error) {
			console.warn('[OrchestratorBridge] Failed to send message:', error);
		}
	}

	private handleMessage(event: MessageEvent): void {
		const message = event.data as OrchestratorMessage;
		if (!message || typeof message.type !== 'string' || !message.type.startsWith('orchestrator:')) {
			return;
		}

		// On first orchestrator message, lock down the expected origin
		if (!this.orchestratorOrigin) {
			this.orchestratorOrigin = event.origin;
		}

		// Validate origin on subsequent messages
		if (event.origin !== this.orchestratorOrigin) {
			console.warn('[OrchestratorBridge] Rejected message from unexpected origin:', event.origin);
			return;
		}

		switch (message.type) {
			case 'orchestrator:init':
				this.handleInit(message.payload);
				break;
			case 'orchestrator:reconnect':
				if (event.source === window.opener) this.handleReconnect(message.payload);
				break;
			case 'orchestrator:token-refresh':
				this.handleTokenRefresh(message.payload.token);
				break;
			case 'orchestrator:case-change':
				void this.handleCaseChange(message.payload.caseId, message.payload.accession);
				break;
			case 'orchestrator:audit-ack':
				for (const eventId of message.payload.eventIds) this.unconfirmed.delete(eventId);
				break;
			case 'orchestrator:focus':
				for (const handler of this.focusHandlers) {
					handler(message.payload.state);
				}
				break;
			case 'orchestrator:logout':
				this.handleLogout();
				break;
			case 'orchestrator:heartbeat':
				this.handleHeartbeat(message.payload.timestamp);
				break;
		}
	}

	private handleInit(payload: InitPayload): void {
		// Store orchestrator origin from the init payload for extra validation
		if (payload.orchestratorOrigin) {
			this.orchestratorOrigin = payload.orchestratorOrigin;
		}

		this.context = {
			caseId: payload.caseId,
			accession: payload.accession,
			userId: payload.userId,
			mode: payload.mode ?? 'clinical',
		};
		this.caseDisputed = false;
		this.auditEndpoint = payload.auditEndpoint ?? null;

		this.setState('connected');
		this.startHeartbeatCheck();

		for (const handler of this.initHandlers) {
			handler(payload);
		}
	}

	/** Tell the orchestrator that opened this window what it is showing */
	private sayHello(): void {
		if (!this.context || this.state === 'ended') return;
		this.sendToOrchestrator({
			type: 'viewer:hello',
			payload: { protocolVersion: '1.0', ...this.context },
		});
	}

	/** The orchestrator is back. This never changes the case (SYS-BRG-005, SYS-BRG-006). */
	private handleReconnect(payload: ReconnectPayload): void {
		if (!this.context || this.state === 'ended') return;
		if (payload.userId !== this.context.userId) return;
		if (payload.caseId !== this.context.caseId) {
			this.caseDisputed = true;
			return;
		}

		this.caseDisputed = false;
		this.lastHeartbeat = Date.now();
		this.auditEndpoint = payload.auditEndpoint ?? null;
		this.setState('connected');
		this.handleTokenRefresh(payload.token);
		this.resendUnconfirmed();
	}

	private handleTokenRefresh(token: string): void {
		for (const handler of this.tokenRefreshHandlers) {
			handler(token);
		}
	}

	private async handleCaseChange(caseId: string, accession: string): Promise<void> {
		if (!this.context || this.state === 'ended') return;
		if (this.context.caseId !== caseId) {
			this.context = { ...this.context, caseId, accession, slideCount: undefined };
		}
		this.caseDisputed = false;

		try {
			await Promise.all([...this.caseChangeHandlers].map((handler) => handler(caseId, accession)));
		} catch (error) {
			// Without a confirmation the orchestrator asks again, then warns the user
			console.error('[OrchestratorBridge] Case change failed:', error);
			return;
		}

		// Signed out or switched again in the meantime
		if (this.context?.caseId !== caseId) return;
		this.sendToOrchestrator({ type: 'viewer:case-change-ack', payload: { caseId, accession } });
	}

	private handleLogout(): void {
		this.stopHeartbeatCheck();
		this.deliverUnconfirmed();
		this.unconfirmed.clear();
		this.context = null;
		this.setState('ended');

		for (const handler of this.logoutHandlers) {
			handler();
		}
	}

	private handleHeartbeat(timestamp: number): void {
		this.lastHeartbeat = Date.now();

		// If we were disconnected, we've reconnected
		if (!this.caseDisputed && (this.state === 'disconnected' || this.state === 'lost')) {
			this.setState('connected');
		}

		// Reply with ack
		this.sendToOrchestrator({
			type: 'viewer:heartbeat-ack',
			payload: { timestamp },
		});
	}

	private resendUnconfirmed(): void {
		this.lastAuditSend = Date.now();
		for (const payload of this.unconfirmed.values()) {
			this.sendToOrchestrator({ type: 'viewer:audit-event', payload });
		}
	}

	/**
	 * Last chance, when this window closes or its session ends: hand the
	 * unconfirmed events to the server directly. The server stores each event once,
	 * and refuses them if another user has signed in.
	 */
	private deliverUnconfirmed(): void {
		if (!this.auditEndpoint || !this.context || this.unconfirmed.size === 0) return;
		const url = new URL(this.auditEndpoint, window.location.href);
		if (url.origin !== window.location.origin) return;

		const csrf = document.cookie.match(/(?:^|;\s*)XSRF-TOKEN=([^;]*)/);
		void fetch(url, {
			method: 'POST',
			credentials: 'same-origin',
			keepalive: true,
			headers: {
				'Content-Type': 'application/json',
				...(csrf ? { 'X-XSRF-TOKEN': decodeURIComponent(csrf[1]) } : {}),
			},
			body: JSON.stringify({
				userId: this.context.userId,
				events: [...this.unconfirmed.values()].slice(0, AUDIT_CLOSING_MAX),
			}),
		}).catch(() => {});
	}

	private startHeartbeatCheck(): void {
		this.stopHeartbeatCheck();
		this.lastHeartbeat = Date.now();

		this.heartbeatCheckInterval = setInterval(() => {
			const elapsed = Date.now() - this.lastHeartbeat;
			const orchestratorClosed = !window.opener || window.opener.closed;

			if (elapsed > this.HEARTBEAT_TIMEOUT_MS || this.caseDisputed) this.sayHello();
			if (this.state === 'connected' && this.unconfirmed.size > 0 && Date.now() - this.lastAuditSend > AUDIT_RESEND_MS) {
				this.resendUnconfirmed();
			}

			if (elapsed > this.HEARTBEAT_LOST_MS || orchestratorClosed) {
				// Gone for long, or its window is closed (SYS-BRG-004). Slides stay visible.
				this.setState('lost');
			} else if (elapsed > this.HEARTBEAT_TIMEOUT_MS && this.state === 'connected') {
				// Temporary disconnection
				this.setState('disconnected');
			}
		}, 2000); // Check every 2 seconds
	}

	private stopHeartbeatCheck(): void {
		if (this.heartbeatCheckInterval) {
			clearInterval(this.heartbeatCheckInterval);
			this.heartbeatCheckInterval = null;
		}
	}
}
