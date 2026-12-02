/// Placeholder crate: not used by the Python code yet.
/// Phase 1 Rust performance-core placeholder.
/// No networking, signing, transaction construction, or submission is implemented.
pub fn hex_quantity_to_u64(value: &str) -> Result<u64, &'static str> {
    let raw = value.strip_prefix("0x").ok_or("missing 0x prefix")?;
    u64::from_str_radix(raw, 16).map_err(|_| "invalid hex quantity")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_block_quantity() {
        assert_eq!(hex_quantity_to_u64("0x2105"), Ok(8453));
    }

    #[test]
    fn rejects_invalid_quantity() {
        assert!(hex_quantity_to_u64("not-hex").is_err());
    }
}
