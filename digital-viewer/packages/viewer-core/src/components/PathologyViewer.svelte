<script lang="ts">
  /**
   * PathologyViewer Component - Main Application Shell
   *
   * Integrates all viewer components into a cohesive pathology
   * review interface with FDP (Focus Declaration Protocol) support.
   *
   * Layout:
   * - CaseBanner: Focus announcement overlay (shows on window focus)
   * - CaseIndicator: Persistent header with case identification
   * - Left Panel: CaseSearch + SlideGallery
   * - Center: Viewer (OpenSeadragon)
   * - Right Panel: Reserved for annotations/tools (future)
   */

  import { onMount, onDestroy, tick } from 'svelte';
  import { getApiClient, configureApiClient } from '../api-client';
  import type { CaseDetails, SlideInfo, SlideWithContext, CaseSource } from '../api-client';
  import {
    caseContext,
    currentSlideId,
    slideMetadata,
    diagnosticMode,
    privacyMode,
    resetViewerState,
    authToken,
  } from '../stores';
  import {
    trackCaseOpened,
    trackCaseClosed,
    trackSlideViewed,
    trackDxModeChanged,
  } from '../stores/telemetry-integration';
  import {
    configureSession,
    connectSession,
    registerCase,
    deregisterCase,
    destroySession,
    onSessionWarning,
    createWebSocketSessionHandler,
    type SessionWarning,
  } from '../stores/session-integration';
  import {
    startReviewSession,
    endReviewSession,
    openCase as openReviewCase,
    closeCase as closeReviewCase,
    openSlide as openReviewSlide,
    closeSlide as closeReviewSlide,
    addReviewEventListener,
    removeReviewEventListener,
    type ReviewEvent,
    type UserDeclaredReviewState,
  } from '@pathology/review-state';
  import type { CaseContext } from '../types';
  import { parseRegion } from '../region-link';

  import CaseBanner from './CaseBanner.svelte';
  import CaseIndicator from './CaseIndicator.svelte';
  import CaseSearch from './CaseSearch.svelte';
  import CaseSwitchDialog from './CaseSwitchDialog.svelte';
  import SlideGallery from './SlideGallery.svelte';
  import SlideLabel from './SlideLabel.svelte';
  import Viewer from './Viewer.svelte';
  import FocusMapLayer from './FocusMapLayer.svelte';
  import MeasurementOverlay from './MeasurementOverlay.svelte';
  import ViewerToolsPanel from './ViewerToolsPanel.svelte';
  import ShortcutsHelp from './ShortcutsHelp.svelte';
  import BookmarkPanel from './BookmarkPanel.svelte';
  import FrameNavigator from './FrameNavigator.svelte';
  import { handleKeydown, showShortcutsHelp } from '../stores/shortcuts';
  import type { ShortcutAction } from '../types/shortcuts';
  import { createBookmark, toggleBookmarkPanel, bookmarkPanelVisible, goToNextBookmark, goToPreviousBookmark } from '../stores/bookmark';
  import { undo, redo, pushNavigation } from '../stores/navigation-history';
  import { startMeasurement, cancelMeasurement } from '../stores/measurement';
  import { osdViewer, viewportState } from '../stores';

  /** Tools panel visibility store */
  let toolsPanelOpen = $state(false);

  /** Slide info modal state */
  let showSlideInfoModal = $state(false);
  let slideInfoSlideId = $state<string | null>(null);

  /** Props */
  interface Props {
    /** Tile server URL */
    tileServerUrl?: string;
    /** JWT access token for authenticated tile/API requests (SRS SYS-INT-002) */
    accessToken?: string | null;
    /** Initial case ID to load */
    initialCaseId?: string | null;
    /** Initial slide ID to load */
    initialSlideId?: string | null;
    /** Direct slide file path — shows full UI with a raw image file, until a case is opened */
    directSlideId?: string | null;
    /** Where to open the direct slide: "x,y,width,height" in full-resolution pixels (SRS SYS-LNK-001) */
    directRegion?: string | null;
    /** Offer the StrixQC focus map of a slide (SRS SYS-FMP-003) */
    enableFocusMap?: boolean;
    /** Enable diagnostic mode (defaults to auto based on case source per SRS SYS-DXM-001) */
    enableDiagnosticMode?: boolean | 'auto';
    /** Enable privacy mode */
    enablePrivacyMode?: boolean;
    /** Initial case source (worklist, search, direct, external) */
    initialCaseSource?: CaseSource;
    /** Session service WebSocket URL (optional, enables SYS-SES-* features) */
    sessionServiceUrl?: string | null;
    /** User ID for session service */
    userId?: string | null;
    /** Callback when case changes */
    oncasechange?: (data: { caseId: string; caseDetails: CaseDetails }) => void;
    /** Callback when a case could not be loaded */
    oncaseerror?: (data: { caseId: string }) => void;
    /** Callback when slide changes */
    onslidechange?: (data: { slideId: string; slide: SlideInfo }) => void;
    /** Callback when DX mode changes */
    ondxmodechange?: (data: { enabled: boolean; reason: string }) => void;
    /** Callback when session warning occurs (SYS-SES-004) */
    onsessionwarning?: (data: { warning: SessionWarning }) => void;
    /** Callback when review state is declared (SYS-RVW-001) */
    onreviewstate?: (data: { slideId: string; caseId: string; state: UserDeclaredReviewState }) => void;
  }

  let {
    tileServerUrl = 'http://localhost:8000',
    accessToken = null,
    initialCaseId = null,
    initialSlideId = null,
    directSlideId = null,
    directRegion = null,
    enableFocusMap = false,
    enableDiagnosticMode = 'auto',
    enablePrivacyMode = false,
    initialCaseSource = 'search',
    sessionServiceUrl = null,
    userId = null,
    oncasechange,
    oncaseerror,
    onslidechange,
    ondxmodechange,
    onsessionwarning,
    onreviewstate,
  }: Props = $props();

  /** State */
  let currentCase = $state<CaseDetails | null>(null);
  let slides = $state<SlideInfo[]>([]);
  let selectedSlideId = $state<string | null>(null);
  let leftPanelCollapsed = $state(false);
  let showSettings = $state(false);
  let currentCaseSource = $state<CaseSource>((() => initialCaseSource)());

  /** Case that could not be loaded, for the message in place of the slides or, with a case open, above them */
  let failedCaseId = $state<string | null>(null);

  /** Number of the latest load; an older one that finishes late is dropped */
  let latestLoad = 0;

  /** Case switch dialog state */
  /**
   * The case the box asks about: set as a whole, so that number and name are of
   * one case (issue #45), and complete, so that it opens without another request
   * that could fail (issue #49). Raw: hosts are handed the plain object.
   */
  let pendingCase = $state.raw<{ caseDetails: CaseDetails; source: CaseSource } | null>(null);

  /** Number of the latest pick or cancel; an answer for an older pick is dropped */
  let latestPick = 0;

  /** Session state */
  let sessionInitialized = $state(false);
  let sessionWarningUnsubscribe: (() => void) | null = null;

  /** Review state (SYS-RVW-*) */
  let reviewSessionStarted = $state(false);
  let reviewEventUnsubscribe: (() => void) | null = null;

  /** Configure API client - use getter to capture prop value */
  let client = $derived(configureApiClient({
    baseUrl: tileServerUrl,
    accessToken: accessToken ?? undefined,
  }));

  /** Sync access token to global authToken store when prop changes (SRS SYS-INT-002) */
  $effect(() => {
    authToken.set(accessToken);
    if (accessToken) {
      client.setAccessToken(accessToken);
    }
  });

  /**
   * Determine if diagnostic mode should be enabled (SRS SYS-DXM-001)
   * Clinical worklist cases default to DX mode enabled
   */
  function shouldEnableDiagnosticMode(source: CaseSource, caseDetails?: CaseDetails | null): boolean {
    // If explicitly set (not 'auto'), use that value
    if (enableDiagnosticMode !== 'auto') {
      return enableDiagnosticMode;
    }

    // Case explicitly requires DX mode
    if (caseDetails?.requiresDiagnosticMode) {
      return true;
    }

    // Auto mode: enable for clinical worklist cases (SRS SYS-DXM-001)
    // Worklist = clinical cases that require DX safety features
    return source === 'worklist';
  }

  /** Update diagnostic/privacy mode stores */
  $effect(() => {
    const shouldEnable = shouldEnableDiagnosticMode(currentCaseSource, currentCase);
    diagnosticMode.set(shouldEnable);
  });

  $effect(() => {
    privacyMode.set(enablePrivacyMode);
  });

  /** Load case by ID with source tracking (SRS SYS-DXM-001) */
  async function loadCase(caseId: string, source: CaseSource = 'search'): Promise<void> {
    const thisLoad = ++latestLoad;
    failedCaseId = null;
    try {
      const caseDetails = await client.getCase(caseId);
      if (thisLoad !== latestLoad) return;
      showCase(caseDetails, source);
    } catch (error) {
      console.error('Failed to load case:', error);
      if (thisLoad !== latestLoad) return;
      failedCaseId = caseId;
      oncaseerror?.({ caseId });
    }
  }

  /** Put a case that has been fetched on screen and open it for review */
  function showCase(caseDetails: CaseDetails, source: CaseSource): void {
    const { caseId } = caseDetails;

    // Track case source for DX mode determination
    currentCaseSource = source;
    caseDetails.source = source;

    // The linked slide leaves with the case's arrival: nothing of it may stay under the patient's name
    if (linkedSlideId) {
      // Unless it is the slide the case opens with: the Viewer keeps that one open and does not name it again
      const first = caseDetails.slides[0];
      if (!first || linkedSlideId !== slidePath(caseDetails.caseId, first)) {
        currentSlideId.set(null);
        slideMetadata.set(null);
      }
      regionNotice = null;
    }

    currentCase = caseDetails;
    slides = caseDetails.slides;

    // Update case context store for FDP components
    const context: CaseContext = {
      caseId: caseDetails.caseId,
      patientName: caseDetails.patientName,
      patientDob: caseDetails.patientDob,
    };
    caseContext.set(context);

    // Determine and notify DX mode state (SRS SYS-DXM-001)
    const dxEnabled = shouldEnableDiagnosticMode(source, caseDetails);
    const reason = source === 'worklist'
      ? 'Case loaded from clinical worklist'
      : caseDetails.requiresDiagnosticMode
        ? 'Case requires diagnostic mode'
        : enableDiagnosticMode === true
          ? 'Diagnostic mode explicitly enabled'
          : 'Diagnostic mode not required';
    ondxmodechange?.({ enabled: dxEnabled, reason });

    // Track telemetry events (Tier 2 workflow)
    trackCaseOpened(caseId, source);
    trackDxModeChanged(caseId, dxEnabled, reason);

    // Register with session service (SYS-SES-001)
    if (sessionInitialized) {
      registerCase(caseId, caseDetails.patientName, userId ?? undefined);
    }

    // Open case in review session (SYS-RVW-001)
    if (reviewSessionStarted) {
      const slideIds = caseDetails.slides.map((s) => s.slideId);
      const priority = caseDetails.priority === 'stat' ? 'stat' :
                      caseDetails.priority === 'rush' ? 'urgent' : 'routine';
      openReviewCase(caseId, priority, slideIds);
    }

    oncasechange?.({ caseId, caseDetails });

    // Auto-select first slide if none selected
    if (slides.length > 0 && !selectedSlideId) {
      selectSlide(slides[0]);
    }
  }

  /** Handle case selection from search */
  async function handleCaseSelect(data: { caseId: string; source?: CaseSource }): Promise<void> {
    const { caseId, source = 'search' } = data;
    const thisPick = ++latestPick;
    pendingCase = null;
    failedCaseId = null;

    if (!currentCase || currentCase.caseId === caseId) {
      loadCase(caseId, source);
      return;
    }

    // Another case is open: ask first, with the name of the patient
    try {
      const caseDetails = await client.getCase(caseId);
      if (thisPick === latestPick) pendingCase = { caseDetails, source };
    } catch (error) {
      console.error('Failed to load case:', error);
      if (thisPick === latestPick) failedCaseId = caseId;
    }
  }

  /** Confirm case switch (SYS-SES-005). The new case is already here, so the old one is never closed for nothing. */
  async function confirmCaseSwitch(): Promise<void> {
    if (!pendingCase) return;
    const { caseDetails, source } = pendingCase;
    const thisLoad = ++latestLoad; // drops a load of the old case that is still on its way
    pendingCase = null;

    // Track closing the current case (Tier 2 workflow telemetry)
    if (currentCase) {
      trackCaseClosed(currentCase.caseId);

      // Close case in review session (SYS-RVW-001)
      if (reviewSessionStarted) {
        closeReviewCase(currentCase.caseId);
      }
    }

    // Deregister from session before switching
    if (sessionInitialized) {
      deregisterCase();
    }

    // The old slide's viewer goes before the new case comes, so that nothing of it is carried over
    resetViewerState();
    selectedSlideId = null;
    await tick();
    if (thisLoad === latestLoad) showCase(caseDetails, source);
  }

  /** Cancel case switch; Escape comes here too while the box is still waiting for the name */
  function cancelCaseSwitch(): void {
    latestPick++;
    pendingCase = null;
  }

  /**
   * Select a slide. currentSlideId is left to the Viewer, which names the open
   * slide by its path: a second name here would pass for another slide, and
   * measurements, labels and bookmarks go with that name (issue #48).
   */
  function selectSlide(slide: SlideInfo): void {
    selectedSlideId = slide.slideId;

    // Track slide view (Tier 2 workflow telemetry)
    if (currentCase) {
      trackSlideViewed(currentCase.caseId, slide.slideId);
    }

    // Open slide in review session (SYS-RVW-001)
    if (reviewSessionStarted) {
      openReviewSlide(slide.slideId);
    }

    onslidechange?.({ slideId: slide.slideId, slide });
  }

  /** Handle slide selection from gallery */
  function handleSlideSelect(data: { slide: SlideInfo }): void {
    selectSlide(data.slide);
  }

  /** Handle slide info request from gallery */
  function handleSlideInfo(data: { slide: SlideInfo }): void {
    slideInfoSlideId = data.slide.slideId;
    showSlideInfoModal = true;
  }

  /** Close slide info modal */
  function closeSlideInfoModal(): void {
    showSlideInfoModal = false;
    slideInfoSlideId = null;
  }

  /** Toggle left panel */
  function toggleLeftPanel(): void {
    leftPanelCollapsed = !leftPanelCollapsed;
  }

  /** Handle settings click */
  function handleSettings(): void {
    showSettings = !showSettings;
  }

  /** Initialize review session (SYS-RVW-001) */
  function initializeReviewSession(): void {
    if (reviewSessionStarted) return;

    // Start the review session with the user ID
    const reviewUserId = userId ?? 'anonymous';
    const isDxMode = shouldEnableDiagnosticMode(currentCaseSource, currentCase);
    startReviewSession(reviewUserId, isDxMode);
    reviewSessionStarted = true;

    // Subscribe to review events for Tier 2 persistence and callbacks
    reviewEventUnsubscribe = (() => {
      const listener = (event: ReviewEvent) => {
        // When a review state is declared, notify parent component
        if (event.type === 'status-changed' && event.caseId && event.slideId) {
          const state = event.data as { status?: UserDeclaredReviewState };
          if (state?.status) {
            onreviewstate?.({
              caseId: event.caseId,
              slideId: event.slideId,
              state: state.status,
            });
          }
        }
      };
      addReviewEventListener(listener);
      return () => removeReviewEventListener(listener);
    })();
  }

  /** Initialize session service if configured (SYS-SES-001, SYS-SES-002) */
  async function initializeSession(): Promise<void> {
    if (!sessionServiceUrl || !userId) return;

    try {
      // Configure session handler — pass the JWT so the session-service can
      // verify the caller's identity instead of trusting the client-supplied userId.
      const handler = createWebSocketSessionHandler({
        url: sessionServiceUrl,
        userId,
        token: accessToken ?? undefined,
        heartbeatInterval: 30000, // 30s per SYS-SES-002
        onWarning: (warning) => {
          onsessionwarning?.({ warning });
        },
      });
      configureSession(handler);

      // Connect to session service
      await connectSession();
      sessionInitialized = true;

      // Subscribe to warnings (SYS-SES-004)
      sessionWarningUnsubscribe = onSessionWarning((warning) => {
        onsessionwarning?.({ warning });
      });
    } catch (error) {
      console.warn('[PathologyViewer] Failed to initialize session service:', error);
    }
  }

  /** Lifecycle */
  onMount(() => {
    // Initialize review session (SYS-RVW-001) - this enables the Review tab
    initializeReviewSession();

    // Initialize session service in background (optional — must not block case loading)
    initializeSession();

    // Load initial case if provided (using initial source for DX mode determination)
    if (initialCaseId) {
      loadCase(initialCaseId, initialCaseSource).then(() => {
        if (initialSlideId) {
          const slide = slides.find((s) => s.slideId === initialSlideId);
          if (slide) {
            selectSlide(slide);
          }
        }
      });
    }
  });

  onDestroy(() => {
    // The next case must not appear under this patient's name, nor this one's late answer over it
    latestLoad++;
    caseContext.set(null);
    currentSlideId.set(null);

    // Track case closed when component is destroyed (Tier 2 workflow telemetry)
    if (currentCase) {
      trackCaseClosed(currentCase.caseId);
    }

    // End review session (SYS-RVW-005 - purge session-only state)
    if (reviewSessionStarted) {
      endReviewSession();
      reviewEventUnsubscribe?.();
    }

    // Deregister and cleanup session (SYS-SES-003)
    if (sessionInitialized) {
      deregisterCase();
      destroySession();
      sessionWarningUnsubscribe?.();
    }
  });

  /** The slide of a link, until a case is open: it does not belong to that patient (issue #40) */
  let linkedSlideId = $derived(currentCase ? null : directSlideId);

  /** The path of a slide, by which the Viewer opens and names it */
  function slidePath(caseId: string, slide: SlideInfo): string {
    return `${caseId}/${slide.filename}`;
  }

  /** Computed: path of the slide to show */
  let currentSlidePath = $derived.by(() => {
    // Direct slide mode: bypass case lookup, use raw file path
    if (linkedSlideId) return linkedSlideId;
    if (!currentCase || !selectedSlideId) return null;
    const slide = slides.find((s) => s.slideId === selectedSlideId);
    if (!slide) return null;
    return slidePath(currentCase.caseId, slide);
  });

  /** The place a link asks for. It belongs to the direct slide and to no other. */
  let initialRegion = $derived(linkedSlideId && directRegion !== null ? parseRegion(directRegion) : null);

  /** Said when a link's place cannot be shown: the whole slide must not pass for it (SYS-LNK-002) */
  let regionNotice = $state<string | null>(
    (() =>
      directSlideId && directRegion !== null && !parseRegion(directRegion)
        ? 'The position in this link cannot be read. The whole slide is shown.'
        : null)()
  );

  /** The slide whose focus map can be shown */
  let focusMapSlideId = $derived(linkedSlideId ?? selectedSlideId);

  /** Handle global keyboard shortcuts (SRS UN-WFL-002) */
  function handleGlobalShortcuts(event: KeyboardEvent): void {
    const action = handleKeydown(event);
    if (!action) return;

    const viewer = $osdViewer;

    switch (action) {
      case 'navigation.undo':
        undo();
        break;
      case 'navigation.redo':
        redo();
        break;
      case 'navigation.home':
        viewer?.viewport?.goHome();
        break;
      case 'zoom.in':
        if (viewer) {
          const currentZoom = viewer.viewport.getZoom();
          viewer.viewport.zoomTo(currentZoom * 1.5);
        }
        break;
      case 'zoom.out':
        if (viewer) {
          const currentZoom = viewer.viewport.getZoom();
          viewer.viewport.zoomTo(currentZoom / 1.5);
        }
        break;
      case 'zoom.fit':
        viewer?.viewport?.goHome();
        break;
      case 'bookmark.create':
        createBookmark(`Bookmark`);
        break;
      case 'bookmark.panel.toggle':
        toggleBookmarkPanel();
        break;
      case 'bookmark.next':
        goToNextBookmark();
        break;
      case 'bookmark.previous':
        goToPreviousBookmark();
        break;
      case 'tools.measure.line':
        startMeasurement('line');
        break;
      case 'tools.measure.area':
        startMeasurement('rectangle');
        break;
      case 'tools.panel.toggle':
        toolsPanelOpen = !toolsPanelOpen;
        break;
      case 'slide.next':
        if (currentCase && selectedSlideId) {
          const currentIndex = slides.findIndex(s => s.slideId === selectedSlideId);
          if (currentIndex < slides.length - 1) {
            selectSlide(slides[currentIndex + 1]);
          }
        }
        break;
      case 'slide.previous':
        if (currentCase && selectedSlideId) {
          const currentIndex = slides.findIndex(s => s.slideId === selectedSlideId);
          if (currentIndex > 0) {
            selectSlide(slides[currentIndex - 1]);
          }
        }
        break;
      case 'help.shortcuts':
        showShortcutsHelp();
        break;
    }
  }

  /** Record viewport changes to navigation history */
  $effect(() => {
    const viewport = $viewportState;
    if (viewport && selectedSlideId) {
      pushNavigation(viewport);
    }
  });
</script>

<!-- Global keyboard shortcuts (SRS UN-WFL-002) -->
<svelte:window onkeydown={handleGlobalShortcuts} />

<!-- Shortcuts Help Modal -->
<ShortcutsHelp />

<div class="pathology-viewer">
  <!-- FDP Banner (shows on window focus) -->
  <CaseBanner privacyMode={enablePrivacyMode} />

  <!-- Persistent Header -->
  <CaseIndicator
    privacyMode={enablePrivacyMode}
    onsettings={handleSettings}
  />

  <!-- Main Layout -->
  <div class="pathology-viewer__body">
    <!-- Left Panel: Search + Slide Gallery -->
    <aside
      class={['pathology-viewer__sidebar', { collapsed: leftPanelCollapsed }]}
    >
      <div class="pathology-viewer__sidebar-content">
        <div class="pathology-viewer__search">
          <CaseSearch
            oncaseselect={handleCaseSelect}
            currentCaseId={currentCase?.caseId}
          />
        </div>

        {#if currentCase && failedCaseId}
          <div class="case-notice" role="alert">
            <span>Case {failedCaseId} could not be loaded. Case {currentCase.caseId} is still open.</span>
            <button type="button" aria-label="Close" onclick={() => (failedCaseId = null)}>×</button>
          </div>
        {/if}

        {#if currentCase}
          <div class="pathology-viewer__case-info">
            <div class="case-info__header">
              <span class="case-info__label">Case</span>
              <span class="case-info__id">{currentCase.caseId}</span>
            </div>
            {#if currentCase.diagnosis}
              <div class="case-info__diagnosis">{currentCase.diagnosis}</div>
            {/if}
            {#if currentCase.clinicalHistory}
              <div class="case-info__history">
                <span class="case-info__history-label">Clinical History:</span>
                {currentCase.clinicalHistory}
              </div>
            {/if}
          </div>

          <SlideGallery
            caseId={currentCase.caseId}
            {slides}
            {selectedSlideId}
            onslideselect={handleSlideSelect}
            onslideinfo={handleSlideInfo}
          />
        {:else}
          <div class="pathology-viewer__empty">
            <span class="pathology-viewer__empty-icon">🔬</span>
            <p>Search for a case to begin</p>
          </div>
        {/if}
      </div>

      <button
        class="pathology-viewer__sidebar-toggle"
        onclick={toggleLeftPanel}
        title={leftPanelCollapsed ? 'Show panel' : 'Hide panel'}
        aria-label={leftPanelCollapsed ? 'Show panel' : 'Hide panel'}
      >
        {leftPanelCollapsed ? '▶' : '◀'}
      </button>
    </aside>

    <!-- Center: Viewer -->
    <main class="pathology-viewer__main">
      {#if currentSlidePath}
        <!-- Viewer with measurement overlay -->
        <div class="pathology-viewer__viewer-wrapper">
          <Viewer
            slideId={currentSlidePath}
            config={{ tileServerUrl }}
            {initialRegion}
            onregionoutside={() =>
              (regionNotice = 'The position in this link lies outside this slide. The whole slide is shown.')}
          />
          <MeasurementOverlay />

          {#if regionNotice}
            <div class="region-notice" role="alert">
              {regionNotice}
              <button type="button" aria-label="Close" onclick={() => (regionNotice = null)}>×</button>
            </div>
          {/if}

          {#if enableFocusMap && focusMapSlideId}
            <FocusMapLayer slideId={focusMapSlideId} load={(id) => client.getSlideFocusMap(id)} />
          {/if}

          <!-- Bookmark Panel (collapsible on left side) -->
          {#if $bookmarkPanelVisible}
            <BookmarkPanel position="left" />
          {/if}

          <!-- Tools Panel (collapsible on right side) -->
          <ViewerToolsPanel
            position="right"
            open={toolsPanelOpen}
            onopenchange={(open) => toolsPanelOpen = open}
            onreviewstate={(state) => {
              // Bubble up review state changes with case/slide context
              if (currentCase && selectedSlideId) {
                onreviewstate?.({
                  caseId: currentCase.caseId,
                  slideId: selectedSlideId,
                  state,
                });
              }
            }}
          />

          <!-- Frame Navigator (multi-page OME-TIFF, Z-stacks) -->
          <div class="frame-navigator-container">
            <FrameNavigator />
          </div>

          <!-- Help Button -->
          <button
            class="help-button"
            onclick={() => showShortcutsHelp()}
            title="Version and keyboard shortcuts (?)"
            aria-label="Show version and keyboard shortcuts"
          >
            ?
          </button>
        </div>
      {:else}
        <div class="pathology-viewer__no-slide">
          {#if currentCase}
            <span class="pathology-viewer__no-slide-icon">📋</span>
            <p>Select a slide from the gallery</p>
          {:else if failedCaseId}
            <span class="pathology-viewer__no-slide-icon">⚠</span>
            <p role="alert">Case {failedCaseId} could not be loaded. Reload this window to try again.</p>
          {:else}
            <span class="pathology-viewer__no-slide-icon">🔍</span>
            <p>Search for a case to view slides</p>
          {/if}
        </div>
      {/if}
    </main>
  </div>

  <!-- Case Switch Confirmation Dialog -->
  <CaseSwitchDialog
    open={pendingCase !== null}
    currentCaseId={currentCase?.caseId || ''}
    currentPatient={currentCase?.patientName || ''}
    newCaseId={pendingCase?.caseDetails.caseId ?? ''}
    newPatient={pendingCase?.caseDetails.patientName ?? ''}
    onconfirm={confirmCaseSwitch}
    oncancel={cancelCaseSwitch}
  />

  <!-- Slide Info Modal (triggered by ? button in gallery) -->
  {#if slideInfoSlideId}
    <SlideLabel
      mode="modal"
      open={showSlideInfoModal}
      slideId={slideInfoSlideId}
      showLabelImage={true}
      showMacroImage={true}
      onclose={closeSlideInfoModal}
    />
  {/if}
</div>

<style>
  .pathology-viewer {
    display: flex;
    flex-direction: column;
    height: 100vh;
    background: #0f0f1a;
    color: #fff;
  }

  .pathology-viewer__body {
    display: flex;
    flex: 1;
    overflow: hidden;
  }

  .pathology-viewer__sidebar {
    position: relative;
    width: 320px;
    min-width: 280px;
    background: #1a1a2e;
    border-right: 1px solid #333;
    display: flex;
    flex-direction: column;
    transition: width 200ms ease-out, min-width 200ms ease-out;
  }

  .pathology-viewer__sidebar.collapsed {
    width: 0;
    min-width: 0;
    border-right: none;
  }

  .pathology-viewer__sidebar.collapsed .pathology-viewer__sidebar-content {
    opacity: 0;
    pointer-events: none;
  }

  .pathology-viewer__sidebar-content {
    flex: 1;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    transition: opacity 150ms ease-out;
  }

  .pathology-viewer__search {
    padding: 12px;
    border-bottom: 1px solid #333;
  }

  .case-notice {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    padding: 10px 16px;
    background: rgba(31, 41, 55, 0.95);
    border-bottom: 1px solid #f59e0b;
    color: #fde68a;
    font-size: 0.85rem;
  }

  .case-notice button {
    background: none;
    border: none;
    color: inherit;
    font-size: 1rem;
    cursor: pointer;
  }

  .pathology-viewer__case-info {
    padding: 12px 16px;
    background: rgba(59, 130, 246, 0.1);
    border-bottom: 1px solid #333;
  }

  .case-info__header {
    display: flex;
    align-items: baseline;
    gap: 8px;
    margin-bottom: 4px;
  }

  .case-info__label {
    font-size: 0.7rem;
    font-weight: 600;
    text-transform: uppercase;
    color: #888;
  }

  .case-info__id {
    font-size: 1rem;
    font-weight: 600;
    color: #90caf9;
  }

  .case-info__diagnosis {
    font-size: 0.85rem;
    color: #ccc;
    margin-bottom: 4px;
  }

  .case-info__history {
    font-size: 0.75rem;
    color: #888;
    line-height: 1.4;
  }

  .case-info__history-label {
    font-weight: 500;
    color: #999;
  }

  .pathology-viewer__sidebar-toggle {
    position: absolute;
    top: 50%;
    right: -16px;
    transform: translateY(-50%);
    width: 16px;
    height: 48px;
    background: #1a1a2e;
    border: 1px solid #333;
    border-left: none;
    border-radius: 0 4px 4px 0;
    color: #888;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 0.7rem;
    z-index: 10;
    transition: color 150ms;
  }

  .pathology-viewer__sidebar-toggle:hover {
    color: #fff;
  }

  .pathology-viewer__main {
    flex: 1;
    position: relative;
    background: #000;
  }

  .pathology-viewer__viewer-wrapper {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    bottom: 0;
  }

  .pathology-viewer__empty,
  .pathology-viewer__no-slide {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    height: 100%;
    color: #666;
    text-align: center;
    padding: 24px;
  }

  .pathology-viewer__empty-icon,
  .pathology-viewer__no-slide-icon {
    font-size: 3rem;
    margin-bottom: 12px;
    opacity: 0.5;
  }

  .pathology-viewer__empty p,
  .pathology-viewer__no-slide p {
    margin: 0;
    font-size: 1rem;
  }

  /* Frame Navigator (bottom center) */
  .frame-navigator-container {
    position: absolute;
    bottom: 20px;
    left: 50%;
    transform: translateX(-50%);
    z-index: 100;
  }

  .region-notice {
    position: absolute;
    top: 16px;
    left: 50%;
    transform: translateX(-50%);
    z-index: 110;
    display: flex;
    gap: 12px;
    padding: 10px 14px;
    background: rgba(31, 41, 55, 0.95);
    border: 1px solid #f59e0b;
    border-radius: 6px;
    color: #fde68a;
    font-size: 0.85rem;
  }

  .region-notice button {
    background: none;
    border: none;
    color: inherit;
    font-size: 1rem;
    cursor: pointer;
  }

  /* Help Button */
  .help-button {
    position: absolute;
    bottom: 20px;
    left: 20px;
    width: 40px;
    height: 40px;
    display: flex;
    align-items: center;
    justify-content: center;
    background: rgba(31, 41, 55, 0.9);
    border: 1px solid #4b5563;
    border-radius: 50%;
    color: #9ca3af;
    font-size: 20px;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.2s ease;
    z-index: 100;
  }

  .help-button:hover {
    background: rgba(59, 130, 246, 0.3);
    border-color: #3b82f6;
    color: #60a5fa;
    transform: scale(1.1);
  }

  .help-button:focus {
    outline: none;
    box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.4);
  }
</style>
