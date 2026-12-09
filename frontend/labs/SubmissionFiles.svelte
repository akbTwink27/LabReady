<script lang="ts">
	import { Button, buttonVariants } from '@ggml-org/llama-ui/ui/button';
	import { AlertCircle, FileText, Upload, X } from '@lucide/svelte';
	import type { UploadPolicy } from './labs-api';
	import { formatSize, type CheckedMaterial } from './materials';

	interface Props {
		idPrefix?: string;
		policy: UploadPolicy;
		moveDestinations?: { id: string; title: string }[];
		onMove?: (materialId: string, destinationId: string) => void;
		materials: CheckedMaterial[];
		disabled: boolean;
		onAdd: (files: File[]) => void;
		onRemove: (id: string) => void;
	}

	let {
		idPrefix = 'labs',
		policy,
		materials,
		disabled,
		onAdd,
		onRemove,
		moveDestinations = [],
		onMove
	}: Props = $props();

	let input: HTMLInputElement | undefined = $state();
	let dragDepth = $state(0);
	const accept = $derived(policy.types.flatMap((type) => type.extensions).join(','));

	function handleSelection(event: Event) {
		const input = event.currentTarget as HTMLInputElement;
		onAdd(Array.from(input.files ?? []));
		input.value = '';
	}

	function handleDragEnter(event: DragEvent) {
		event.preventDefault();
		if (!disabled && event.dataTransfer?.types.includes('Files')) dragDepth++;
	}

	function handleDragLeave(event: DragEvent) {
		event.preventDefault();
		if (event.dataTransfer?.types.includes('Files')) dragDepth = Math.max(0, dragDepth - 1);
	}

	function handleDragOver(event: DragEvent) {
		event.preventDefault();
		if (event.dataTransfer) event.dataTransfer.dropEffect = disabled ? 'none' : 'copy';
	}

	function handleDrop(event: DragEvent) {
		event.preventDefault();
		dragDepth = 0;
		if (!disabled) onAdd(Array.from(event.dataTransfer?.files ?? []));
	}
</script>

<section class="flex flex-col gap-3" aria-labelledby={`${idPrefix}-files-title`}>
	<h2 id={`${idPrefix}-files-title`} class="text-label">Материалы работы</h2>
	<p id={`${idPrefix}-upload-hint`} class="text-body-sm text-muted-foreground">
		{policy.types.map((type) => `${type.label} (${type.extensions.join(', ')})`).join(' · ')}. До {policy.maxFiles}
		файлов, до {formatSize(policy.maxFileBytes)} на файл.
	</p>

	<input
		id={`${idPrefix}-files`}
		{accept}
		bind:this={input}
		class="hidden"
		{disabled}
		multiple
		onchange={handleSelection}
		type="file"
	/>
	<button
		aria-describedby={`${idPrefix}-upload-hint`}
		class={[
			buttonVariants({ variant: 'outline' }),
			'h-auto min-h-24 w-full flex-col gap-1 whitespace-normal rounded-xl border-dashed py-4 text-center',
			dragDepth > 0 && 'border-primary bg-accent'
		]}
		{disabled}
		onclick={() => input?.click()}
		ondragenter={handleDragEnter}
		ondragleave={handleDragLeave}
		ondragover={handleDragOver}
		ondrop={handleDrop}
		type="button"
	>
		<Upload aria-hidden="true" class="size-5 text-muted-foreground" />
		<span>Выбрать файлы</span>
		<span class="text-caption font-normal text-muted-foreground">Или перетащите их сюда</span>
	</button>

	{#if materials.length}
		<ul
			class="divide-y divide-border rounded-xl border border-border"
			aria-label="Прикреплённые файлы"
		>
			{#each materials as material (material.id)}
				<li class="grid min-w-0 grid-cols-[auto_minmax(0,1fr)_auto] items-start gap-3 px-3 py-2.5">
					{#if material.error}
						<AlertCircle aria-hidden="true" class="mt-1 size-4 text-destructive" />
					{:else}
						<FileText aria-hidden="true" class="mt-1 size-4 text-muted-foreground" />
					{/if}
					<div class="min-w-0">
						<p class="text-body-sm wrap-anywhere">{material.file.name}</p>
						<p class="text-caption text-muted-foreground">{formatSize(material.file.size)}</p>
						{#if material.error}
							<p class="text-caption text-destructive">{material.error}</p>
						{/if}
						{#if moveDestinations.length}
							<select
								aria-label={`Переместить ${material.file.name}`}
								class="mt-1 max-w-full rounded border border-border bg-background p-1 text-caption"
								{disabled}
								value=""
								onchange={(event) => {
									onMove?.(material.id, event.currentTarget.value);
									event.currentTarget.value = '';
								}}
							>
								<option value="">Переместить файл</option>
								{#each moveDestinations as destination (destination.id)}
									<option value={destination.id}>{destination.title}</option>
								{/each}
							</select>
						{/if}
					</div>
					<Button
						aria-label={`Удалить ${material.file.name}`}
						{disabled}
						onclick={() => onRemove(material.id)}
						size="icon"
						type="button"
						variant="ghost"
					>
						<X aria-hidden="true" class="size-4" />
					</Button>
				</li>
			{/each}
		</ul>
	{/if}
</section>
