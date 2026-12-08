import type { UploadPolicy } from './labs-api';

export interface Material {
	id: string;
	file: File;
}

export interface CheckedMaterial extends Material {
	typeId?: string;
	error?: string;
}

const formatNumber = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 });

export function formatSize(bytes: number): string {
	if (bytes < 1024) return `${bytes} Б`;
	if (bytes < 1024 * 1024) return `${formatNumber.format(bytes / 1024)} КиБ`;
	return `${formatNumber.format(bytes / (1024 * 1024))} МиБ`;
}

export function checkMaterials(materials: Material[], policy: UploadPolicy): CheckedMaterial[] {
	const validNames = new Set<string>();

	return materials.map((material) => {
		const { file } = material;
		const name = file.name.toLowerCase();
		const dot = name.lastIndexOf('.');
		const extension = dot > 0 ? name.slice(dot) : '';
		const type = policy.types.find((type) => type.extensions.includes(extension));
		if (!type) return { ...material, error: 'Формат файла не поддерживается.' };
		if (file.size === 0) return { ...material, error: 'Файл пуст.' };
		if (file.size > policy.maxFileBytes) {
			return { ...material, error: `Размер файла превышает ${formatSize(policy.maxFileBytes)}.` };
		}
		if (validNames.has(name)) return { ...material, error: 'Файл с таким именем уже добавлен.' };
		if (validNames.size >= policy.maxFiles) {
			return { ...material, error: `Можно прикрепить до ${policy.maxFiles} файлов.` };
		}

		validNames.add(name);
		return { ...material, typeId: type.id };
	});
}
