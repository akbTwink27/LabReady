<script lang="ts">
	import * as Alert from '@ggml-org/llama-ui/ui/alert';
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import * as Card from '@ggml-org/llama-ui/ui/card';
	import { Label } from '@ggml-org/llama-ui/ui/label';
	import * as Select from '@ggml-org/llama-ui/ui/select';
	import { ArrowLeft, CircleCheck, CircleHelp, CircleX } from '@lucide/svelte';
	import { APP_NAME, ROUTES } from '#lib/constants/index.ts';
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import SubmissionFiles from './SubmissionFiles.svelte';
	import {
		fetchCatalog,
		FIXTURES,
		submitRun,
		VERDICT_LABELS,
		type Catalog,
		type Scenario
	} from './labs-api';
	import { checkMaterials, type Material } from './materials';

	let catalog = $state<Catalog>();
	let catalogError = $state('');
	let assignmentId = $state('');
	let variantId = $state('');
	let criteriaVersionId = $state('');
	let materials = $state.raw<Material[]>([]);
	let scenario = $state<Scenario>('ready');
	let isSubmitting = $state(false);
	let submissionError = $state('');
	let result = $state<Awaited<ReturnType<typeof submitRun>> | null>(null);
	let idempotencyKey: string | undefined;
	let catalogRequest: AbortController | undefined;
	let runRequest: AbortController | undefined;

	const assignment = $derived(catalog?.assignments.find((item) => item.id === assignmentId));
	const variants = $derived(assignment?.variants ?? []);
	const versions = $derived(
		assignment?.criteriaVersions.filter(
			(version) => !variantId || version.variants[variantId]?.length
		) ?? []
	);
	const requirements = $derived(
		versions.find((version) => version.id === criteriaVersionId)?.variants[variantId]
	);
	const checkedMaterials = $derived(catalog ? checkMaterials(materials, catalog.upload) : []);
	const canUseFixtures = $derived(import.meta.env.DEV && catalog?.fixturesEnabled);
	const missingMaterials = $derived(
		catalog?.upload.types.filter(
			(type) => type.required && !checkedMaterials.some((material) => material.typeId === type.id)
		) ?? []
	);

	const disabledReason = $derived.by(() => {
		if (isSubmitting) return 'Отправляем материалы одной сдачей.';
		if (!canUseFixtures) return 'Запуск тестовой проверки доступен в режиме разработки.';
		if (result) return 'Чтобы отправить работу снова, начните новую проверку.';
		if (!assignment) return 'Выберите лабораторную.';
		if (!variantId) return 'Выберите вариант.';
		if (!requirements?.length) return 'Выберите версию критериев.';
		if (checkedMaterials.some((material) => material.error))
			return 'Удалите или замените файлы с ошибками.';
		if (missingMaterials.length) {
			return `Добавьте требуемые материалы (${missingMaterials.map((type) => type.label.toLowerCase()).join(', ')}).`;
		}
		return '';
	});

	onMount(() => {
		void loadCatalog();
		return () => {
			catalogRequest?.abort();
			runRequest?.abort();
		};
	});

	async function loadCatalog() {
		const controller = new AbortController();
		catalogRequest = controller;
		catalogError = '';
		try {
			const loaded = await fetchCatalog(controller.signal);
			catalog = loaded;
			if (loaded.assignments.length === 1) assignmentId = loaded.assignments[0].id;
		} catch {
			if (!controller.signal.aborted) {
				catalogError = 'Не удалось загрузить список лабораторных. Повторите попытку.';
			}
		}
	}

	function clearRun() {
		idempotencyKey = undefined;
		submissionError = '';
		result = null;
	}

	function chooseAssignment(id: string) {
		assignmentId = id;
		variantId = '';
		criteriaVersionId = '';
		clearRun();
	}

	function chooseVariant(id: string) {
		variantId = id;
		criteriaVersionId = '';
		clearRun();
	}

	function addFiles(files: File[]) {
		if (!files.length) return;
		materials = [...materials, ...files.map((file) => ({ id: crypto.randomUUID(), file }))];
		clearRun();
	}

	function removeFile(id: string) {
		materials = materials.filter((material) => material.id !== id);
		clearRun();
	}

	function startNewRun() {
		materials = [];
		clearRun();
	}

	async function handleSubmit(event: SubmitEvent) {
		event.preventDefault();
		if (disabledReason) return;

		isSubmitting = true;
		submissionError = '';
		const controller = new AbortController();
		runRequest = controller;
		idempotencyKey ??= crypto.randomUUID();
		try {
			result = await submitRun(
				{
					assignmentId,
					criteriaVersionId,
					variantId,
					files: checkedMaterials.map(({ file }) => file),
					idempotencyKey,
					scenario
				},
				controller.signal
			);
		} catch (error) {
			if (!controller.signal.aborted) {
				submissionError =
					error instanceof Error && !(error instanceof TypeError)
						? error.message
						: 'Связь с сервером прервалась. Файлы остались в форме. Повторите попытку.';
			}
		} finally {
			isSubmitting = false;
		}
	}
</script>

<svelte:head>
	<title>Проверка лабораторных — {APP_NAME}</title>
</svelte:head>

{#snippet picker(
	id: string,
	label: string,
	placeholder: string,
	value: string,
	options: { id: string; title: string }[],
	onChange: (value: string) => void,
	disabled: boolean
)}
	<div class="flex min-w-0 flex-col gap-2">
		<Label for={id}>{label}</Label>
		<Select.Root
			{disabled}
			items={options.map((option) => ({ value: option.id, label: option.title }))}
			onValueChange={onChange}
			type="single"
			{value}
		>
			<Select.Trigger class="w-full min-w-0" {id}>
				<span class="truncate"
					>{options.find((option) => option.id === value)?.title ?? placeholder}</span
				>
			</Select.Trigger>
			<Select.Content lang="ru" class="max-w-[calc(100vw-2rem)]">
				{#each options as option (option.id)}
					<Select.Item label={option.title} value={option.id}>{option.title}</Select.Item>
				{/each}
			</Select.Content>
		</Select.Root>
	</div>
{/snippet}

<main
	lang="ru"
	class="mx-auto flex w-full max-w-3xl flex-col gap-5 px-4 pb-16 pt-(--page-top) md:px-8 md:pt-8"
>
	<header class="flex flex-wrap items-center justify-between gap-3">
		<h1 class="text-heading tracking-tight">Проверка лабораторных</h1>
		<Button href={resolve(ROUTES.START)} size="sm" variant="ghost">
			<ArrowLeft aria-hidden="true" class="size-4" />
			Вернуться в чат
		</Button>
	</header>

	{#if catalogError}
		<Alert.Root variant="destructive">
			<CircleX aria-hidden="true" />
			<Alert.Description>{catalogError}</Alert.Description>
		</Alert.Root>
		<div><Button onclick={loadCatalog} variant="outline">Загрузить снова</Button></div>
	{:else if !catalog}
		<p class="text-body-sm text-muted-foreground" role="status">Загружаем лабораторные работы…</p>
	{:else if !catalog.assignments.length}
		<p class="text-body-sm text-muted-foreground">Нет доступных лабораторных работ.</p>
	{:else}
		<Card.Root>
			<Card.Header>
				<Card.Title>Одна работа</Card.Title>
				<Card.Description>Выберите вариант и приложите отчёт и SQL-файл.</Card.Description>
			</Card.Header>
			<Card.Content>
				<form aria-busy={isSubmitting} class="flex flex-col gap-6" onsubmit={handleSubmit}>
					<div class="flex flex-col gap-4">
						{@render picker(
							'labs-assignment',
							'Лабораторная',
							'Выберите лабораторную',
							assignmentId,
							catalog.assignments,
							chooseAssignment,
							isSubmitting
						)}
						{#if assignment}
							<p class="text-caption text-muted-foreground">{assignment.source}</p>
						{/if}
						<div class="grid gap-4 sm:grid-cols-2">
							{@render picker(
								'labs-variant',
								'Вариант',
								'Выберите вариант',
								variantId,
								variants,
								chooseVariant,
								isSubmitting || !assignment
							)}
							{@render picker(
								'labs-criteria',
								'Версия критериев',
								'Выберите версию',
								criteriaVersionId,
								versions,
								(id) => {
									criteriaVersionId = id;
									clearRun();
								},
								isSubmitting || !variantId
							)}
						</div>

						{#if requirements?.length}
							<section
								aria-labelledby="labs-criteria-title"
								class="rounded-xl border border-border bg-muted/40 p-4"
							>
								<h2 id="labs-criteria-title" class="text-label">Требования варианта</h2>
								<ul class="mt-2 list-disc space-y-2 pl-4 text-body-sm">
									{#each requirements as criterion (criterion.id)}
										<li>
											<span class="font-medium">{criterion.title}</span>
											<p class="text-muted-foreground">{criterion.description}</p>
										</li>
									{/each}
								</ul>
							</section>
						{/if}
					</div>

					<SubmissionFiles
						disabled={isSubmitting}
						materials={checkedMaterials}
						onAdd={addFiles}
						onRemove={removeFile}
						policy={catalog.upload}
					/>

					{#if canUseFixtures}
						{@render picker(
							'labs-fixture',
							'Тестовый ответ',
							'',
							scenario,
							Object.entries(FIXTURES).map(([id, title]) => ({ id, title })),
							(id) => {
								scenario = id as Scenario;
								clearRun();
							},
							isSubmitting
						)}
					{:else if import.meta.env.DEV}
						<p class="text-caption text-muted-foreground">Тестовые ответы на сервере выключены.</p>
					{/if}

					<div class="flex flex-wrap items-center gap-x-4 gap-y-2">
						<Button
							aria-describedby={disabledReason ? 'labs-submit-hint' : undefined}
							disabled={!!disabledReason}
							type="submit"
						>
							{isSubmitting ? 'Отправляем…' : 'Запустить проверку'}
						</Button>
						{#if disabledReason}
							<p id="labs-submit-hint" class="text-body-sm text-muted-foreground">
								{disabledReason}
							</p>
						{/if}
					</div>

					{#if submissionError}
						<Alert.Root variant="destructive">
							<CircleX aria-hidden="true" />
							<Alert.Title>Техническая ошибка</Alert.Title>
							<Alert.Description>{submissionError}</Alert.Description>
						</Alert.Root>
					{/if}
					{#if result}
						<Alert.Root>
							{#if result.verdict === 'ready'}
								<CircleCheck aria-hidden="true" />
							{:else}
								<CircleHelp aria-hidden="true" />
							{/if}
							<Alert.Title>Тестовый результат · {VERDICT_LABELS[result.verdict]}</Alert.Title>
							<Alert.Description>{result.message}</Alert.Description>
						</Alert.Root>
						<div>
							<Button onclick={startNewRun} type="button" variant="outline">Новая проверка</Button>
						</div>
					{/if}
				</form>
			</Card.Content>
		</Card.Root>
	{/if}
</main>
