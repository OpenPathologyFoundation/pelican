/**
 * Orchestrator bridge: losing Starling and finding it again
 *
 * VVP Test Cases: TEST-BRG-001, 004, 005, 006, 008, 011, 012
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
