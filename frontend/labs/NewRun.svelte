<script lang="ts">
	import * as Alert from '@ggml-org/llama-ui/ui/alert';
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import * as Card from '@ggml-org/llama-ui/ui/card';
	import { Label } from '@ggml-org/llama-ui/ui/label';
	import { CircleCheck, CircleHelp, CircleX } from '@lucide/svelte';
	import { goto } from '#lib/utils/navigation.ts';
	import { onMount, tick } from 'svelte';
	import OptionPicker from './OptionPicker.svelte';
	import SubmissionFiles from './SubmissionFiles.svelte';
	import LocalRun from './LocalRun.svelte';
	import {
		LabsApiError,
		FIXTURES,
		submitFixture,
		submitRun,
		VERDICT_LABELS,
		type Catalog,
		type FixtureResult,
		type Scenario,
		type SubmissionIssue
	} from './labs-api';
	import {
		asPendingRun,
		draft,
		forgetPendingRun,
		groupFolders,
		readPendingRun,
		writePendingRun,
		type DraftSubmission,
		type PendingRun
	} from './drafts';
	import { runHref } from './labs-navigation';
	import { checkMaterials, formatSize } from './materials';

	let {
		catalog,
		preset,
		resume = false
	}: {
		catalog: Catalog;
		preset?: { assignmentId?: string; variantId?: string; criteriaVersionId?: string };
		resume?: boolean;
	} = $props();

	let assignmentId = $state('');
	let useCatalog = $state(false);
	const localAvailable = $derived(catalog.windowsPaths && catalog.manualAssignment && !resume);
	let criteriaVersionId = $state('');
	let groups = $state.raw<DraftSubmission[]>([]);
	let batch = $state(false);
	let scenario = $state<Scenario>('ready');
	let isSubmitting = $state(false);
	let submissionError = $state('');
	let localError = $state('');
	let submitIssues = $state<SubmissionIssue[]>([]);
	let result = $state<FixtureResult | null>(null);
	let requestController: AbortController | undefined;
	let idempotencyKey = $state<string>();
	let recovered = $state.raw<PendingRun | null>(null);
	let submitAlert: HTMLDivElement | undefined = $state();
	let folderInput: HTMLInputElement | undefined = $state();
	let singleFileInput: HTMLInputElement | undefined = $state();

	const canUseFixtures = $derived(import.meta.env.DEV && catalog.fixturesEnabled);
	const canRun = $derived(catalog.runsEnabled === true || canUseFixtures);
	const maxSubmissions = $derived(catalog.upload.maxSubmissions ?? 1);
	const canBatch = $derived(catalog.runsEnabled === true && maxSubmissions > 1);
	const oneFileCompatible = $derived(
		catalog.upload.types.filter(({ required }) => required).length <= 1
	);
	const assignment = $derived(catalog.assignments.find((item) => item.id === assignmentId));
	const versions = $derived(
		assignment?.criteriaVersions.map((version) => ({
			id: version.id,
			title: version.approved ? `${version.title} · утверждена` : version.title
		})) ?? []
	);
	const version = $derived(
		assignment?.criteriaVersions.find((item) => item.id === criteriaVersionId)
	);
	const variants = $derived(
		assignment?.variants.filter((item) => !version || !!version.variants[item.id]?.length) ?? []
	);
	const activeGroups = $derived(batch ? groups : groups.slice(0, 1));
	const checked = $derived.by(() => {
		let nextKey = 1;
		return activeGroups.map((group) => {
			const files = checkMaterials(group.materials, catalog.upload).map((material) => ({
				...material,
				key: `file-${nextKey++}`
			}));
			return {
				group,
				files,
				missing: catalog.upload.types.filter(
					(type) => type.required && !files.some((material) => material.typeId === type.id)
				),
				requirements: version?.variants[group.variantId]
			};
		});
	});
	const inputs = $derived(
		checked.map(({ group, files }) => ({
			variantId: group.variantId,
			label: batch ? group.label.trim() || undefined : undefined,
			files: files.map(({ file }) => file)
		}))
	);
	const totalBytes = $derived(
		inputs.flatMap(({ files }) => files).reduce((sum, file) => sum + file.size, 0)
	);

	const matchesRecovered = $derived.by(() => {
		if (!recovered) return true;
		const present = asPendingRun(recovered.key, assignmentId, criteriaVersionId, batch, inputs);
		return JSON.stringify(present) === JSON.stringify(recovered);
	});

	const disabledReason = $derived.by(() => {
		if (isSubmitting) return 'Отправляем материалы. Дождитесь ответа сервера.';
		if (!canRun) return 'Этот сервер пока не принимает лабораторные работы для проверки.';
		if (result) return 'Чтобы отправить работу снова, начните новую проверку.';
		if (!assignment) return 'Выберите лабораторную.';
		if (!batch && !groups[0]?.variantId) return 'Выберите вариант.';
		if (!version) return 'Выберите версию критериев.';
		if (checked.some(({ requirements }) => !requirements?.length))
			return 'Выберите подходящий вариант в каждой сдаче.';
		if (checked.some(({ files }) => files.some((material) => material.error)))
			return 'Удалите или замените файлы с ошибками.';
		const missing = checked.find(({ missing }) => missing.length)?.missing;
		if (missing)
			return `Добавьте требуемые материалы (${missing.map((type) => type.label.toLowerCase()).join(', ')}).`;
		if (checked.some(({ files }) => !files.length)) return 'Добавьте файлы в каждую сдачу.';
		if (catalog.upload.maxRequestBytes && totalBytes > catalog.upload.maxRequestBytes) {
			return `Размер пакета превышает ${formatSize(catalog.upload.maxRequestBytes)}.`;
		}
		if (!matchesRecovered) return 'Выберите те же файлы в каждой сдаче или сбросьте ключ отправки.';
		return '';
	});

	onMount(() => {
		useCatalog = !!preset?.assignmentId && preset.assignmentId !== 'manual';
		const previous = resume ? readPendingRun() : null;
		recovered = previous;
		batch = !!previous?.batch && canBatch;
		const requestedAssignment = previous?.assignmentId ?? preset?.assignmentId;
		const initial =
			catalog.assignments.find((item) => item.id === requestedAssignment) ??
			(catalog.assignments.length === 1 ? catalog.assignments[0] : undefined);
		if (initial) assignmentId = initial.id;
		const requestedVersion = previous?.criteriaVersionId ?? preset?.criteriaVersionId;
		if (initial?.criteriaVersions.some((item) => item.id === requestedVersion)) {
			criteriaVersionId = requestedVersion ?? '';
		}
		groups = previous
			? previous.submissions.map((item) => draft(item.label, item.variantId))
			: [
					draft(
						'',
						initial?.variants.some((item) => item.id === preset?.variantId) ? preset?.variantId : ''
					)
				];
		return () => requestController?.abort();
	});

	function clearRun() {
		idempotencyKey = undefined;
		submissionError = '';
		localError = '';
		submitIssues = [];
		result = null;
	}

	function updateGroup(id: string, update: Partial<DraftSubmission>) {
		groups = groups.map((group) => (group.id === id ? { ...group, ...update } : group));
		clearRun();
	}

	function switchMode(nextBatch: boolean) {
		batch = nextBatch;
		clearRun();
	}

	function chooseAssignment(id: string) {
		assignmentId = id;
		criteriaVersionId = '';
		groups = groups.map((group) => ({ ...group, variantId: '' }));
		clearRun();
	}

	function chooseVersion(id: string) {
		criteriaVersionId = id;
		const selected = assignment?.criteriaVersions.find((item) => item.id === id);
		groups = groups.map((group) => ({
			...group,
			variantId: selected?.variants[group.variantId]?.length ? group.variantId : ''
		}));
		clearRun();
	}

	function addFiles(group: DraftSubmission, files: File[]) {
		if (!files.length) return;
		updateGroup(group.id, {
			materials: [...group.materials, ...files.map((file) => ({ id: crypto.randomUUID(), file }))]
		});
	}

	function removeFile(group: DraftSubmission, id: string) {
		updateGroup(group.id, { materials: group.materials.filter((material) => material.id !== id) });
	}

	function insertGroups(additions: DraftSubmission[], replaceEmpty = false) {
		if (!additions.length) return;
		const base =
			replaceEmpty && groups.length === 1 && !groups[0].materials.length && !groups[0].label
				? []
				: groups;
		if (base.length + additions.length > maxSubmissions) {
			localError = `В одном пакете можно отправить до ${maxSubmissions} сдач.`;
			return;
		}
		groups = [...base, ...additions];
		clearRun();
	}

	function removeGroup(groupId: string) {
		groups = groups.filter((group) => group.id !== groupId);
		if (!groups.length) groups = [draft()];
		clearRun();
	}

	function moveFile(source: DraftSubmission, materialId: string, destinationId: string) {
		const material = source.materials.find((item) => item.id === materialId);
		if (!material || !destinationId) return;
		if (destinationId === 'new') {
			if (groups.length >= maxSubmissions) return;
			const next = draft('', source.variantId);
			groups = [...groups, { ...next, materials: [material] }];
		}
		groups = groups.map((group) => {
			if (group.id === source.id)
				return { ...group, materials: group.materials.filter((item) => item.id !== materialId) };
			if (group.id === destinationId)
				return { ...group, materials: [...group.materials, material] };
			return group;
		});
		clearRun();
	}

	function mergeGroups(source: DraftSubmission, destinationId: string) {
		if (!destinationId) return;
		groups = groups
			.filter((group) => group.id !== source.id)
			.map((group) =>
				group.id === destinationId
					? { ...group, materials: [...group.materials, ...source.materials] }
					: group
			);
		clearRun();
	}

	function abandonResume() {
		if (recovered) forgetPendingRun(recovered.key);
		recovered = null;
		clearRun();
	}

	function startNewRun() {
		groups = [draft('', groups[0]?.variantId)];
		clearRun();
	}

	async function handleSubmit(event: SubmitEvent) {
		event.preventDefault();
		if (disabledReason) return;
		isSubmitting = true;
		submissionError = '';
		submitIssues = [];
		localError = '';
		const controller = new AbortController();
		requestController = controller;
		const key = recovered?.key ?? (idempotencyKey ??= crypto.randomUUID());
		const request = { assignmentId, criteriaVersionId, submissions: inputs, idempotencyKey: key };
		try {
			if (canUseFixtures) {
				result = await submitFixture(request, scenario, controller.signal);
			} else {
				writePendingRun(asPendingRun(key, assignmentId, criteriaVersionId, batch, inputs));
				const accepted = await submitRun(request, controller.signal);
				forgetPendingRun(key);
				if (!controller.signal.aborted) await goto(runHref(accepted.runId));
			}
		} catch (error) {
			if (controller.signal.aborted) return;
			if (error instanceof LabsApiError) {
				submitIssues = error.issues;
				submissionError =
					error.status === 409
						? `${error.message} Проверьте историю или сбросьте ключ отправки.`
						: error.message;
			} else {
				submissionError = 'Связь с сервером прервалась. Файлы остались в форме. Повторите попытку.';
			}
			await tick();
			submitAlert?.focus();
		} finally {
			isSubmitting = false;
		}
	}
</script>

{#if localAvailable}
	<div class="flex flex-wrap gap-2" role="group" aria-label="Источник задания">
		<Button type="button" variant={useCatalog ? 'outline' : 'default'}
			aria-pressed={!useCatalog} onclick={() => (useCatalog = false)}>По методичке</Button>
		<Button type="button" variant={useCatalog ? 'default' : 'outline'}
			aria-pressed={useCatalog} onclick={() => (useCatalog = true)}>Из каталога</Button>
	</div>
{/if}

{#if localAvailable && !useCatalog && catalog.manualAssignment}
	<LocalRun assignment={catalog.manualAssignment} maxSubmissions={maxSubmissions} />
{:else if !catalog.assignments.length}
	<p class="text-body-sm text-muted-foreground">Нет доступных лабораторных работ.</p>
{:else}
	<Card.Root>
		<Card.Header>
			<Card.Title>Новая проверка</Card.Title>
			{#if canBatch}
				<div class="flex flex-wrap gap-2 pt-2" role="group" aria-label="Режим загрузки">
					<Button
						type="button"
						aria-pressed={!batch}
						disabled={isSubmitting}
						onclick={() => switchMode(false)}
						variant={!batch ? 'default' : 'outline'}>Одна работа</Button
					>
					<Button
						type="button"
						aria-pressed={batch}
						disabled={isSubmitting}
						onclick={() => switchMode(true)}
						variant={batch ? 'default' : 'outline'}>Пакет работ</Button
					>
				</div>
			{:else}
				<Card.Description>Одна работа. Выберите вариант и приложите материалы.</Card.Description>
			{/if}
		</Card.Header>
		<Card.Content>
			<form aria-busy={isSubmitting} class="flex min-w-0 flex-col gap-5" onsubmit={handleSubmit}>
				{#if recovered}
					<Alert.Root>
						<CircleHelp aria-hidden="true" />
						<Alert.Title>Незавершённая отправка</Alert.Title>
						<Alert.Description>
							Выберите те же файлы и повторите отправку. Если сервер принял запуск, он уже виден в
							истории.
						</Alert.Description>
					</Alert.Root>
					<div>
						<Button type="button" disabled={isSubmitting} variant="outline" onclick={abandonResume}
							>Сбросить ключ отправки</Button
						>
					</div>
				{/if}
				<OptionPicker
					id="labs-assignment"
					label="Лабораторная"
					placeholder="Выберите лабораторную"
					value={assignmentId}
					options={catalog.assignments}
					onChange={chooseAssignment}
					disabled={isSubmitting}
				/>
				{#if assignment}
					<p class="text-caption text-muted-foreground">{assignment.source}</p>
				{/if}
				<div class="grid gap-4 sm:grid-cols-2">
					{#if !batch && groups[0]}
						<OptionPicker
							id="labs-variant"
							label="Вариант"
							placeholder="Выберите вариант"
							value={groups[0].variantId}
							options={variants}
							onChange={(variantId) => updateGroup(groups[0].id, { variantId })}
							disabled={isSubmitting || !assignment}
						/>
					{/if}
					<OptionPicker
						id="labs-criteria"
						label="Версия критериев"
						placeholder="Выберите версию"
						value={criteriaVersionId}
						options={versions}
						onChange={chooseVersion}
						disabled={isSubmitting || !assignment || (!batch && !groups[0]?.variantId)}
					/>
				</div>

				{#if batch}
					<div class="flex flex-wrap items-center gap-2">
						<Button
							type="button"
							disabled={isSubmitting || groups.length >= maxSubmissions}
							variant="outline"
							onclick={() => insertGroups([draft()])}>Добавить сдачу</Button
						>
						<Button
							type="button"
							disabled={isSubmitting}
							variant="outline"
							onclick={() => folderInput?.click()}>Выбрать папку с работами</Button
						>
						<input
							type="file"
							id="labs-folders"
							class="hidden"
							bind:this={folderInput}
							webkitdirectory
							multiple
							onchange={(event) => {
								insertGroups(groupFolders(Array.from(event.currentTarget.files ?? [])), true);
								event.currentTarget.value = '';
							}}
						/>
						{#if oneFileCompatible}
							<Button
								type="button"
								variant="outline"
								disabled={isSubmitting}
								onclick={() => singleFileInput?.click()}>Один файл — одна сдача</Button
							>
							<input
								type="file"
								class="hidden"
								bind:this={singleFileInput}
								multiple
								onchange={(event) => {
									insertGroups(
										Array.from(event.currentTarget.files ?? []).map((file) =>
											draft(file.name.slice(0, 120), '', [file])
										),
										true
									);
									event.currentTarget.value = '';
								}}
							/>
						{/if}
						<p class="text-caption text-muted-foreground">
							Сдач {groups.length} из {maxSubmissions}. Вложенная папка считается одной сдачей.
						</p>
					</div>
				{/if}

				{#each checked as { group, files, missing, requirements }, index (group.id)}
					{@const destinations = activeGroups
						.filter((item) => item.id !== group.id)
						.map((item) => ({
							id: item.id,
							title: item.label || `Сдача ${activeGroups.indexOf(item) + 1}`
						}))}
					{@const groupIssues = submitIssues.filter((issue) => issue.submissionIndex === index)}
					<section
						class={batch
							? 'flex min-w-0 flex-col gap-4 rounded-xl border border-border p-3 sm:p-4'
							: 'flex min-w-0 flex-col gap-4'}
						aria-label={`Сдача ${index + 1}`}
					>
						{#if batch}
							<div class="grid items-end gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]">
								<div class="flex min-w-0 flex-col gap-2">
									<Label for={`labs-label-${group.id}`}>Сдача {index + 1}</Label>
									<input
										id={`labs-label-${group.id}`}
										type="text"
										class="h-9 min-w-0 rounded-md border border-border bg-background px-3 text-body-sm"
										maxlength="120"
										placeholder="Имя или номер работы"
										value={group.label}
										disabled={isSubmitting}
										oninput={(event) => updateGroup(group.id, { label: event.currentTarget.value })}
									/>
								</div>
								<OptionPicker
									id={`labs-variant-${group.id}`}
									label="Вариант"
									placeholder="Выберите вариант"
									value={group.variantId}
									options={variants}
									onChange={(variantId) => updateGroup(group.id, { variantId })}
									disabled={isSubmitting || !assignment}
								/>
								<Button
									type="button"
									variant="ghost"
									disabled={isSubmitting}
									onclick={() => removeGroup(group.id)}>Удалить сдачу {index + 1}</Button
								>
							</div>
							{#if destinations.length}
								<label class="flex flex-wrap items-center gap-2 text-caption text-muted-foreground">
									Объединить со сдачей
									<select
										class="max-w-full rounded border border-border bg-background p-1 text-foreground"
										disabled={isSubmitting}
										onchange={(event) => mergeGroups(group, event.currentTarget.value)}
									>
										<option value="">Выбрать сдачу</option>
										{#each destinations as item (item.id)}<option value={item.id}
												>{item.title}</option
											>{/each}
									</select>
								</label>
							{/if}
						{/if}
						{#if requirements?.length}
							<details open={!batch} class="rounded-xl border border-border bg-muted/40 p-3 sm:p-4">
								<summary class="cursor-pointer text-label">Требования варианта</summary>
								<ul class="mt-2 list-disc space-y-2 pl-4 text-body-sm">
									{#each requirements as criterion (criterion.id)}
										<li>
											<span class="font-medium">{criterion.title}</span>
											<p class="text-muted-foreground">{criterion.description}</p>
											{#if criterion.reference}<span class="text-caption text-muted-foreground"
													>{criterion.reference}</span
												>{/if}
										</li>
									{/each}
								</ul>
							</details>
						{/if}
						{#if recovered?.submissions[index]}
							<p class="text-caption text-muted-foreground">
								Для повтора: {recovered.submissions[index].selectedFiles
									.map(({ name }) => name)
									.join(', ')}.
							</p>
						{/if}
						<SubmissionFiles
							idPrefix={batch ? `labs-${group.id}` : 'labs'}
							disabled={isSubmitting}
							materials={files.map((file) => ({
								...file,
								error:
									file.error || groupIssues.find((issue) => issue.fileKey === file.key)?.message
							}))}
							onAdd={(selected) => addFiles(group, selected)}
							onRemove={(id) => removeFile(group, id)}
							policy={catalog.upload}
							moveDestinations={batch
								? [
										...destinations,
										...(groups.length < maxSubmissions
											? [{ id: 'new', title: 'В новую сдачу' }]
											: [])
									]
								: []}
							onMove={(materialId, destinationId) => moveFile(group, materialId, destinationId)}
						/>
						{#if batch && missing.length}
							<p class="text-caption text-muted-foreground">
								Нужно добавить {missing.map(({ label }) => label).join(', ')}.
							</p>
						{/if}
						{#each groupIssues.filter((issue) => !issue.fileKey || !files.some((file) => file.key === issue.fileKey)) as issue}
							<p class="text-body-sm text-destructive">{issue.message}</p>
						{/each}
					</section>
				{/each}

				{#if canUseFixtures}
					<OptionPicker
						id="labs-fixture"
						label="Тестовый ответ"
						value={scenario}
						options={Object.entries(FIXTURES).map(([id, title]) => ({ id, title }))}
						onChange={(id) => {
							scenario = id as Scenario;
							clearRun();
						}}
						disabled={isSubmitting}
					/>
				{/if}

				{#if localError}<p class="text-body-sm text-destructive" role="alert">{localError}</p>{/if}

				<div class="flex flex-wrap items-center gap-x-4 gap-y-2">
					<Button
						aria-describedby={disabledReason ? 'labs-submit-hint' : undefined}
						disabled={!!disabledReason}
						type="submit"
					>
						{isSubmitting ? 'Отправляем…' : 'Запустить проверку'}
					</Button>
					{#if disabledReason}
						<p id="labs-submit-hint" class="text-body-sm text-muted-foreground" aria-live="polite">
							{disabledReason}
						</p>
					{/if}
				</div>

				{#if submissionError}
					<div tabindex="-1" bind:this={submitAlert}>
						<Alert.Root variant="destructive">
							<CircleX aria-hidden="true" />
							<Alert.Title
								>{canUseFixtures && scenario === 'error'
									? 'Техническая ошибка'
									: 'Не удалось отправить работу'}</Alert.Title
							>
							<Alert.Description>{submissionError}</Alert.Description>
							{#each submitIssues.filter((issue) => issue.submissionIndex === null) as issue}
								<Alert.Description>{issue.message}</Alert.Description>
							{/each}
						</Alert.Root>
					</div>
					{#if idempotencyKey && catalog.runsEnabled}
						<div>
							<Button
								type="button"
								variant="outline"
								onclick={() => {
									forgetPendingRun(idempotencyKey ?? '');
									clearRun();
								}}>Начать новую отправку</Button
							>
						</div>
					{/if}
				{/if}
				{#if result}
					<Alert.Root>
						{#if result.verdict === 'ready'}<CircleCheck aria-hidden="true" />{:else}<CircleHelp
								aria-hidden="true"
							/>{/if}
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
