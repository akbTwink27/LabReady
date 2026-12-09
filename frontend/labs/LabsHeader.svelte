<script lang="ts">
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import { ArrowLeft } from '@lucide/svelte';
	import { APP_NAME, ROUTES } from '#lib/constants/index.ts';
	import { resolve } from '$app/paths';
	import type { Snippet } from 'svelte';

	let {
		title,
		home = false,
		actions
	}: { title: string; home?: boolean; actions?: Snippet } = $props();
</script>

<svelte:head>
	<title>{title} — {APP_NAME}</title>
</svelte:head>

<header class="flex flex-wrap items-center justify-between gap-3">
	<div class="min-w-0">
		{#if !home}
			<Button href={resolve(ROUTES.LABS)} size="sm" variant="ghost" class="-ml-2">
				<ArrowLeft aria-hidden="true" class="size-4" />
				К проверкам
			</Button>
		{/if}
		<h1 class="text-heading wrap-anywhere tracking-tight">{title}</h1>
	</div>
	<div class="flex flex-wrap items-center gap-1">
		{@render actions?.()}
		{#if home}
			<Button href={resolve('/labs/criteria')} size="sm" variant="ghost">Критерии</Button>
			<Button href={resolve(ROUTES.START)} size="sm" variant="ghost">
				<ArrowLeft aria-hidden="true" class="size-4" />
				Вернуться в чат
			</Button>
		{/if}
	</div>
</header>
