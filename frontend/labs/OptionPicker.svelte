<script lang="ts">
	import { Label } from '@ggml-org/llama-ui/ui/label';
	import * as Select from '@ggml-org/llama-ui/ui/select';

	let {
		id,
		label,
		placeholder = 'Выберите значение',
		value,
		options,
		onChange,
		disabled = false
	}: {
		id: string;
		label: string;
		placeholder?: string;
		value: string;
		options: { id: string; title: string }[];
		onChange: (value: string) => void;
		disabled?: boolean;
	} = $props();
</script>

<div class="flex min-w-0 flex-col gap-2">
	<Label for={id} id={`${id}-label`}>{label}</Label>
	<Select.Root
		{disabled}
		items={options.map((option) => ({ value: option.id, label: option.title }))}
		onValueChange={onChange}
		type="single"
		{value}
	>
		<Select.Trigger aria-labelledby={`${id}-label`} class="w-full min-w-0" {id}>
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
