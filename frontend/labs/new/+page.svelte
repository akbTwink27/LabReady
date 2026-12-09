<script lang="ts">
	import * as Alert from '@ggml-org/llama-ui/ui/alert';
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import { CircleX } from '@lucide/svelte';
	import { page } from '$app/state';
	import { onMount } from 'svelte';
	import LabsHeader from '../LabsHeader.svelte';
	import NewRun from '../NewRun.svelte';
	import { labsParams } from '../labs-navigation';
	import { fetchCatalog, type Catalog } from '../labs-api';

	let catalog = $state<Catalog>();
	let error = $state('');
	let request: AbortController | undefined;
	const params = $derived(labsParams(page.url));

	async function load() {
		request?.abort();
		const controller = new AbortController();
		request = controller;
		error = '';
		try {
			const data = await fetchCatalog(controller.signal);
			if (!controller.signal.aborted) catalog = data;
		} catch {
			if (!controller.signal.aborted) error = 'Не удалось загрузить список лабораторных.';
		}
	}

	onMount(() => {
		void load();
		return () => request?.abort();
	});
</script>

<main
	lang="ru"
	class="mx-auto flex w-full max-w-5xl flex-col gap-5 px-4 pb-16 pt-(--page-top) md:px-8 md:pt-8"
>
	<LabsHeader title="Проверка лабораторных" />
	{#if error}
		<Alert.Root variant="destructive"
			><CircleX aria-hidden="true" /><Alert.Description>{error}</Alert.Description></Alert.Root
		>
		<div><Button variant="outline" onclick={load}>Загрузить снова</Button></div>
	{:else if !catalog}
		<p class="text-body-sm text-muted-foreground" role="status">Загружаем лабораторные работы…</p>
	{:else}
		{#key page.url.href}
			<NewRun
				{catalog}
				resume={params.get('resume') === '1'}
				preset={{
					assignmentId: params.get('assignment') ?? undefined,
					variantId: params.get('variant') ?? undefined,
					criteriaVersionId: params.get('version') ?? undefined
				}}
			/>
		{/key}
	{/if}
</main>
