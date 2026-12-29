export interface SupplementImagePayload {
  data: string;
  media_type: string;
}

export interface PendingSupplement {
  id: string;
  content: string;
  image_count?: number;
  image_run_id?: string;
}

export const SUPPLEMENT_IMAGE_TYPES = 'image/png,image/jpeg,image/webp,image/gif,image/bmp';
const IMAGE_TYPES = new Set(SUPPLEMENT_IMAGE_TYPES.split(','));
const MAX_FILES = 4;
const MAX_BYTES = 10 * 1024 * 1024;

export interface SupplementDraftImage { file: File; url: string }

export function prepareSupplementImages(files: File[], current: SupplementDraftImage[]): SupplementDraftImage[] {
  if (files.some(file => !IMAGE_TYPES.has(file.type) || !file.size)) throw new Error('请选择有效的 PNG、JPEG、WebP、GIF 或 BMP 图片');
  if (current.length + files.length > MAX_FILES) throw new Error('最多添加 4 张图片');
  if ([...current.map(image => image.file), ...files].reduce((total, file) => total + file.size, 0) > MAX_BYTES) {
    throw new Error('图片总大小不得超过 10 MiB');
  }
  return files.map(file => ({ file, url: URL.createObjectURL(file) }));
}

export function readSupplementImage(file: File): Promise<SupplementImagePayload> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = reader.onabort = () => reject(new Error('无法读取图片'));
    reader.onload = () => {
      const data = typeof reader.result === 'string' ? reader.result.split(',')[1] : undefined;
      if (!data) reject(new Error('无法读取图片'));
      else resolve({ data, media_type: file.type });
    };
    reader.readAsDataURL(file);
  });
}

export function supplementImagePath(sessionId: string, runId: string) {
  return `/chat/${encodeURIComponent(sessionId)}/runs/${encodeURIComponent(runId)}/inject-images`;
}
