//! Native image clipboard support. Decode entirely in memory; never save a file.
use arboard::{Clipboard, ImageData};
use base64::{engine::general_purpose, Engine as _};
use image::{ImageDecoder, ImageFormat, ImageReader, Limits};
use std::{
    borrow::Cow,
    io::Cursor,
    sync::{Arc, Mutex},
};

const PNG_DATA_URL_PREFIX: &str = "data:image/png;base64,";
const MAX_PNG_BYTES: usize = 16 * 1024 * 1024;
const MAX_BASE64_BYTES: usize = MAX_PNG_BYTES.div_ceil(3) * 4;
const MAX_DIMENSION: u32 = 32_768;
const MAX_PIXELS: u64 = 16 * 1024 * 1024;

// Keep the clipboard alive for Linux/X11, where ownership ends when it is dropped.
// Initialize lazily: an unavailable clipboard must not prevent app startup.
#[derive(Default)]
pub(crate) struct ShareClipboard(Arc<Mutex<Option<Clipboard>>>);

fn validate_dimensions(width: u32, height: u32) -> Result<(), String> {
    if width == 0
        || height == 0
        || width > MAX_DIMENSION
        || height > MAX_DIMENSION
        || u64::from(width) * u64::from(height) > MAX_PIXELS
    {
        return Err("PNG dimensions exceed clipboard limits".to_string());
    }
    Ok(())
}

fn decode_share_image(data_url: &str) -> Result<ImageData<'static>, String> {
    let encoded = data_url
        .strip_prefix(PNG_DATA_URL_PREFIX)
        .ok_or_else(|| "Expected a base64 PNG data URL".to_string())?;
    if encoded.is_empty() {
        return Err("PNG data URL is empty".to_string());
    }
    if encoded.len() > MAX_BASE64_BYTES {
        return Err("PNG exceeds the 16 MiB clipboard limit".to_string());
    }
    let png = general_purpose::STANDARD
        .decode(encoded)
        .map_err(|e| format!("Invalid PNG base64: {e}"))?;
    if png.len() > MAX_PNG_BYTES {
        return Err("PNG exceeds the 16 MiB clipboard limit".to_string());
    }
    let mut reader = ImageReader::with_format(Cursor::new(png), ImageFormat::Png);
    let mut limits = Limits::default();
    limits.max_image_width = Some(MAX_DIMENSION);
    limits.max_image_height = Some(MAX_DIMENSION);
    limits.max_alloc = Some(128 * 1024 * 1024);
    reader.limits(limits);
    let decoder = reader
        .into_decoder()
        .map_err(|e| format!("Invalid PNG: {e}"))?;
    let (width, height) = decoder.dimensions();
    // Check RGBA allocation before decompression, including conversion from 16-bit PNG.
    validate_dimensions(width, height)?;
    let rgba = image::DynamicImage::from_decoder(decoder)
        .map_err(|e| format!("PNG decode failed: {e}"))?
        .into_rgba8();
    Ok(ImageData {
        width: width as usize,
        height: height as usize,
        bytes: Cow::Owned(rgba.into_raw()),
    })
}

fn copy_to_clipboard(data_url: &str, clipboard: &Mutex<Option<Clipboard>>) -> Result<(), String> {
    let image = decode_share_image(data_url)?;
    let mut guard = clipboard
        .lock()
        .map_err(|_| "Clipboard lock failed".to_string())?;
    if guard.is_none() {
        *guard = Some(Clipboard::new().map_err(|e| format!("Cannot open clipboard: {e}"))?);
    }
    guard
        .as_mut()
        .ok_or_else(|| "Clipboard unavailable".to_string())?
        .set_image(image)
        .map_err(|e| format!("Cannot copy PNG to clipboard: {e}"))
}

/// Frontend: invoke('copy_share_image', { dataUrl }). Resolves to null on success.
#[tauri::command]
pub(crate) async fn copy_share_image(
    data_url: String,
    clipboard: tauri::State<'_, ShareClipboard>,
) -> Result<(), String> {
    let clipboard = Arc::clone(&clipboard.0);
    tauri::async_runtime::spawn_blocking(move || copy_to_clipboard(&data_url, &clipboard))
        .await
        .map_err(|e| format!("Clipboard task failed: {e}"))?
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::{codecs::png::PngEncoder, ExtendedColorType, ImageEncoder};

    fn png_data_url(pixels: &[u8], width: u32, height: u32, color: ExtendedColorType) -> String {
        let mut png = Vec::new();
        PngEncoder::new(&mut png)
            .write_image(pixels, width, height, color)
            .unwrap();
        format!(
            "{PNG_DATA_URL_PREFIX}{}",
            general_purpose::STANDARD.encode(png)
        )
    }

    #[test]
    fn decodes_png_preserving_rgba_and_dimensions() {
        let pixels = [255, 0, 0, 128, 0, 255, 0, 255];
        let result =
            decode_share_image(&png_data_url(&pixels, 2, 1, ExtendedColorType::Rgba8)).unwrap();
        assert_eq!((result.width, result.height), (2, 1));
        assert_eq!(result.bytes.as_ref(), pixels);
    }

    #[test]
    fn converts_rgb_png_to_rgba() {
        let result =
            decode_share_image(&png_data_url(&[10, 20, 30], 1, 1, ExtendedColorType::Rgb8))
                .unwrap();
        assert_eq!(result.bytes.as_ref(), [10, 20, 30, 255]);
    }

    #[test]
    fn rejects_wrong_mime_missing_prefix_and_empty_payload() {
        for input in [
            "",
            "aGVsbG8=",
            "data:image/jpeg;base64,aGVsbG8=",
            "data:image/png,aGVsbG8=",
            PNG_DATA_URL_PREFIX,
        ] {
            assert!(decode_share_image(input).is_err(), "accepted {input}");
        }
    }

    #[test]
    fn rejects_invalid_base64_and_non_png_bytes() {
        for payload in ["%%%", "aGVsbG8=", "/9j/4AAQSkZJRg=="] {
            assert!(decode_share_image(&format!("{PNG_DATA_URL_PREFIX}{payload}")).is_err());
        }
    }

    #[test]
    fn rejects_truncated_png() {
        let url = png_data_url(&[1, 2, 3, 255], 1, 1, ExtendedColorType::Rgba8);
        let mut bytes = general_purpose::STANDARD
            .decode(url.strip_prefix(PNG_DATA_URL_PREFIX).unwrap())
            .unwrap();
        bytes.truncate(bytes.len() / 2);
        assert!(decode_share_image(&format!(
            "{PNG_DATA_URL_PREFIX}{}",
            general_purpose::STANDARD.encode(bytes)
        ))
        .is_err());
    }

    #[test]
    fn rejects_oversized_encoded_payload_before_decoding() {
        let input = format!("{PNG_DATA_URL_PREFIX}{}", "A".repeat(MAX_BASE64_BYTES + 1));
        assert!(decode_share_image(&input).unwrap_err().contains("16 MiB"));
    }

    #[test]
    fn rejects_excessive_png_dimensions() {
        let width = MAX_DIMENSION + 1;
        let url = png_data_url(
            &vec![0; width as usize * 4],
            width,
            1,
            ExtendedColorType::Rgba8,
        );
        assert!(decode_share_image(&url).is_err());
    }

    // Opt-in only: requires a graphical session and replaces the OS clipboard contents.
    #[test]
    #[ignore = "writes the real system clipboard; run explicitly in a graphical session"]
    fn native_clipboard_roundtrip() {
        let pixels = [255, 0, 0, 255, 0, 255, 0, 255];
        let url = png_data_url(&pixels, 2, 1, ExtendedColorType::Rgba8);
        let state = ShareClipboard::default();
        // Exercise the exact worker path used by the Tauri command.
        let _state = std::thread::spawn(move || {
            copy_to_clipboard(&url, &state.0).unwrap();
            state
        })
        .join()
        .unwrap();
        let mut reader = Clipboard::new().unwrap();
        let actual = reader.get_image().unwrap();
        assert_eq!((actual.width, actual.height), (2, 1));
        assert_eq!(actual.bytes.as_ref(), pixels);
    }

    #[test]
    fn enforces_pixel_budget_and_nonzero_dimensions() {
        assert!(validate_dimensions(4096, 4096).is_ok());
        assert!(validate_dimensions(4096, 4097).is_err());
        assert!(validate_dimensions(0, 1).is_err());
        assert!(validate_dimensions(1, 0).is_err());
        assert!(validate_dimensions(u32::MAX, u32::MAX).is_err());
    }
}
