<script lang="ts">
  /** For slide-switch.test.ts: a parent that changes the viewer's slide */
  import Viewer from '../components/Viewer.svelte';

  let slideId = $state<string | null>(null);

  export function show(id: string): void {
    slideId = id;
  }
</script>

<Viewer {slideId} />
