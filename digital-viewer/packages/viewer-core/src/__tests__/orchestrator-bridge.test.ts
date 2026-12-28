/**
 * Orchestrator bridge: losing Starling and finding it again
 *
 * VVP Test Cases: TEST-BRG-001, 004, 005, 006, 008, 011, 012, 013
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { OrchestratorBridge, type BridgeState } from '../orchestrator-bridge';

const ORIGIN = 'https://starling.example';
const CONTEXT = { caseId: 'S26-0003', accession: 'S26-0003', userId: 'user-1' };

class FakeChannel {
	static last: FakeChannel | null = null;
	onmessage: ((event: { data: unknown }) => void) | null = null;
	close = vi.fn();
	constructor(public name: string) {
		FakeChannel.last = this;
	}
}

describe('OrchestratorBridge', () => {
	let bridge: OrchestratorBridge;
	let opener: { closed: boolean; postMessage: ReturnType<typeof vi.fn> };
	let states: BridgeState[];
	let tokens: string[];
	let cases: string[];

	function receive(type: string, payload: unknown, from: { origin?: string; source?: unknown } = {}) {
		const event = new Event('message');
		Object.assign(event, { origin: ORIGIN, source: opener, data: { type, payload }, ...from });
		window.dispatchEvent(event);
	}
	const reconnect = (change = {}, from = {}) =>
		receive('orchestrator:reconnect', { token: 'fresh', ...CONTEXT, ...change }, from);
	const hellos = () =>
		opener.postMessage.mock.calls.filter(([m]) => m.type === 'viewer:hello').map(([m, target]) => ({ ...m.payload, target }));

	beforeEach(() => {
		vi.useFakeTimers();
		vi.stubGlobal('BroadcastChannel', FakeChannel);
		opener = { closed: false, postMessage: vi.fn() };
		Object.defineProperty(window, 'opener', { configurable: true, value: opener });
		states = [];
		tokens = [];
		cases = [];
		bridge = new OrchestratorBridge();
		bridge.onStateChange((s) => states.push(s));
		bridge.onTokenRefresh((t) => tokens.push(t));
		bridge.onCaseChange((c) => cases.push(c));
		bridge.initialize();
		receive('orchestrator:init', {
			...CONTEXT, token: 'first', tileServerUrl: '/tiles', sessionServiceUrl: '/ws', orchestratorOrigin: ORIGIN,
		});
	});

	afterEach(() => {
		bridge.destroy();
		vi.useRealTimers();
		vi.unstubAllGlobals();
	});

	it('says hello when a reloaded Starling asks, only to the origin that opened it, without a token', () => {
		bridge.sendCaseLoaded('S26-0003', 2);
		FakeChannel.last!.onmessage!({ data: { type: 'orchestrator:looking' } });
		expect(hellos()).toEqual([
			{ protocolVersion: '1.0', ...CONTEXT, mode: 'clinical', slideCount: 2, target: ORIGIN },
		]);
	});

	it('says hello by itself once heartbeats stop, and not while they arrive', () => {
		for (let i = 0; i < 6; i++) {
			vi.advanceTimersByTime(5000);
			receive('orchestrator:heartbeat', { timestamp: 1 });
		}
		expect(hellos()).toHaveLength(0);
		vi.advanceTimersByTime(20000);
		expect(hellos().length).toBeGreaterThan(0);
		expect(bridge.getState()).toBe('disconnected');
	});

	it('comes back after more than 60 seconds with a fresh token and the same case', () => {
		vi.advanceTimersByTime(90000);
		expect(bridge.getState()).toBe('lost');
		reconnect();
		expect(states).toEqual(['connected', 'disconnected', 'lost', 'connected']);
		expect(tokens).toEqual(['fresh']);
		expect(cases).toEqual([]);
		vi.advanceTimersByTime(10000);
		expect(bridge.getState()).toBe('connected');
	});

	it('comes back when heartbeats resume after more than 60 seconds', () => {
		vi.advanceTimersByTime(90000);
		receive('orchestrator:heartbeat', { timestamp: 1 });
		expect(bridge.getState()).toBe('connected');
	});

	it('refuses a reconnect for another case and keeps saying which case it shows', () => {
		vi.advanceTimersByTime(90000);
		opener.postMessage.mockClear();
		reconnect({ caseId: 'S26-0008', accession: 'S26-0008' });
		expect(bridge.getState()).toBe('lost');
		expect(tokens).toEqual([]);
		expect(cases).toEqual([]);

		receive('orchestrator:heartbeat', { timestamp: 1 });
		expect(bridge.getState()).toBe('lost');
		vi.advanceTimersByTime(2000);
		expect(hellos()).toMatchObject([{ caseId: 'S26-0003' }]);
		reconnect();
		vi.advanceTimersByTime(4000);
		expect(hellos()).toHaveLength(1);
	});

	it('refuses a reconnect for another user, from another origin or from another window', () => {
		vi.spyOn(console, 'warn').mockImplementation(() => {});
		vi.advanceTimersByTime(90000);
		reconnect({ userId: 'user-2' });
		reconnect({}, { origin: 'https://elsewhere.example' });
		reconnect({}, { source: {} });
		expect(bridge.getState()).toBe('lost');
		expect(tokens).toEqual([]);
	});

	it('names the switched case in later greetings', () => {
		receive('orchestrator:case-change', { caseId: 'S26-0008', accession: 'S26-0008' });
		vi.advanceTimersByTime(16100);
		expect(hellos()[0]).toMatchObject({ caseId: 'S26-0008', accession: 'S26-0008', userId: 'user-1' });
	});

	describe('case change', () => {
		const change = (caseId: string) => receive('orchestrator:case-change', { caseId, accession: caseId });
		const acks = () =>
			opener.postMessage.mock.calls.filter(([m]) => m.type === 'viewer:case-change-ack').map(([m, target]) => ({ ...m.payload, target }));
		const settle = () => vi.advanceTimersByTimeAsync(0);

		it('confirms only when the previous case is gone', async () => {
			let gone = () => {};
			bridge.onCaseChange(() => new Promise<void>((resolve) => (gone = resolve)));
			change('S26-0008');
			await settle();
			expect(acks()).toEqual([]);
			gone();
			await settle();
			expect(acks()).toEqual([{ caseId: 'S26-0008', accession: 'S26-0008', target: ORIGIN }]);
		});

		it('confirms a repeated request again', async () => {
			change('S26-0008');
			change('S26-0008');
			await settle();
			expect(acks()).toHaveLength(2);
		});

		it('does not confirm a change that failed, one already replaced by another, or one after sign-out', async () => {
			vi.spyOn(console, 'error').mockImplementation(() => {});
			const off = bridge.onCaseChange(() => {
				throw new Error('no');
			});
			change('S26-0008');
			await settle();
			expect(acks()).toEqual([]);
			off();

			change('S26-0008');
			change('S26-0009');
			await settle();
			expect(acks()).toMatchObject([{ caseId: 'S26-0009' }]);

			opener.postMessage.mockClear();
			change('S26-0010');
			receive('orchestrator:logout', {});
			change('S26-0011');
			await settle();
			expect(acks()).toEqual([]);
		});

		it('names a case that was changed inside the viewer', () => {
			bridge.sendCaseLoaded('S26-0008', 3);
			FakeChannel.last!.onmessage!({ data: { type: 'orchestrator:looking' } });
			expect(hellos()).toMatchObject([{ caseId: 'S26-0008', accession: 'S26-0008', slideCount: 3 }]);
		});
	});

	describe('audit events', () => {
		const ENDPOINT = '/api/viewer-events';
		let post: ReturnType<typeof vi.fn>;
		const view = (slideId: string) =>
			bridge.sendAuditEvent({
				eventType: 'VIEWER_SLIDE_VIEWED', caseId: 'S26-0003', slideId, accessionNumber: 'S26-0003', occurredAt: 'now',
			});
		const events = () => opener.postMessage.mock.calls.map(([m]) => m).filter((m) => m.type === 'viewer:audit-event').map((m) => m.payload);
		const slides = () => events().map((e) => e.slideId);
		const confirm = (...eventIds: string[]) => receive('orchestrator:audit-ack', { eventIds });
		const beat = (ms: number) => {
			for (let t = 0; t < ms; t += 5000) {
				vi.advanceTimersByTime(5000);
				receive('orchestrator:heartbeat', { timestamp: 1 });
			}
		};
		const direct = () => post.mock.calls.map(([url, init]) => ({ url: String(url), init, body: JSON.parse(init.body) }));

		beforeEach(() => {
			post = vi.fn(() => Promise.resolve({ ok: true }));
			vi.stubGlobal('fetch', post);
			reconnect({ auditEndpoint: ENDPOINT });
			opener.postMessage.mockClear();
		});

		it('are sent again, with the same ID, when a reloaded Starling is back, until it confirms them', () => {
			view('1');
			view('2');
			const [first, second] = events();
			expect(first.eventId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
			expect(second.eventId).not.toBe(first.eventId);
			confirm(first.eventId);
			opener.postMessage.mockClear();

			reconnect({ auditEndpoint: ENDPOINT });
			expect(events()).toEqual([second]);
			confirm(second.eventId);
			opener.postMessage.mockClear();
			reconnect({ auditEndpoint: ENDPOINT });
			expect(events()).toEqual([]);
		});

		it('are sent again after 30 seconds without confirmation, not while Starling is away', () => {
			view('1');
			beat(25000);
			expect(slides()).toEqual(['1']);
			beat(10000);
			expect(slides()).toEqual(['1', '1']);
			vi.advanceTimersByTime(300000);
			expect(slides().length).toBeLessThanOrEqual(2);
		});

		it('are not given to a Starling of another user', () => {
			view('1');
			opener.postMessage.mockClear();
			reconnect({ auditEndpoint: ENDPOINT, userId: 'user-2' });
			expect(events()).toEqual([]);
		});

		it('go to the server directly when the viewer closes, if they are unconfirmed', () => {
			document.cookie = 'XSRF-TOKEN=abc';
			view('1');
			window.dispatchEvent(new Event('pagehide'));
			const [{ url, init, body }] = direct();
			expect(url).toBe(window.location.origin + ENDPOINT);
			expect(init).toMatchObject({ keepalive: true, credentials: 'same-origin', headers: { 'X-XSRF-TOKEN': 'abc' } });
			expect(body).toMatchObject({ userId: 'user-1', events: [{ slideId: '1', eventId: events()[0].eventId }] });

			post.mockClear();
			confirm(events()[0].eventId);
			window.dispatchEvent(new Event('pagehide'));
			expect(post).not.toHaveBeenCalled();
		});

		it('go to the server directly at sign-out and are then forgotten', () => {
			view('1');
			receive('orchestrator:logout', {});
			expect(direct()[0].body.events).toHaveLength(1);
			window.dispatchEvent(new Event('pagehide'));
			expect(post).toHaveBeenCalledTimes(1);
		});

		it('never go to another origin', () => {
			reconnect({ auditEndpoint: 'https://elsewhere.example/api' });
			view('1');
			window.dispatchEvent(new Event('pagehide'));
			expect(post).not.toHaveBeenCalled();
		});

		it('are sent once to an older Starling, which confirms nothing', () => {
			reconnect();
			view('1');
			beat(60000);
			reconnect();
			window.dispatchEvent(new Event('pagehide'));
			expect(slides()).toEqual(['1']);
			expect(post).not.toHaveBeenCalled();
		});

		it('get a valid ID without HTTPS, where crypto.randomUUID is missing', () => {
			const real = crypto;
			vi.stubGlobal('crypto', { getRandomValues: real.getRandomValues.bind(real) });
			view('1');
			expect(events()[0].eventId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
		});

		it('are kept in memory only', () => {
			view('1');
			expect(localStorage.length + sessionStorage.length).toBe(0);
		});
	});

	it('warns at once when the window of Starling is closed', () => {
		opener.closed = true;
		vi.advanceTimersByTime(2000);
		expect(bridge.getState()).toBe('lost');
	});

	it('stays ended after sign-out', () => {
		receive('orchestrator:logout', {});
		opener.postMessage.mockClear();
		FakeChannel.last!.onmessage!({ data: { type: 'orchestrator:looking' } });
		reconnect();
		vi.advanceTimersByTime(90000);
		expect(bridge.getState()).toBe('ended');
		expect(hellos()).toHaveLength(0);
		expect(tokens).toEqual([]);
	});
});
