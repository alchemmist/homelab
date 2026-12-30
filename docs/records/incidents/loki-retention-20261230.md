# Loki retention recovery, 2026-12-30

Times are UTC. On December 30 the production Loki compactor repeatedly failed
retention on `index_20803` with `invalid checksum`. The gzip stream passed
validation. The compressed source SHA-256 was
`31842b6a52dfc39687637932892ff57830d47cb3666cb7695916e3a8bba4c2c6`.
A byte-for-byte backup and the checked candidate were retained outside the
volume, accessible only to root on the same host. This is not offsite backup.

Of 7,873 series, one failed its existing CRC32C. The V3 page marker length was
524,307 inside a 59-byte series. The only single-bit correction satisfying the
stored CRC32C changed that length to 19 (decompressed offset 420888, bit 3).
Independent decoding confirmed a 19-byte marker, matching timestamps, size and
entry count with the encoded chunk, and an existing matching chunk key. No
stored checksum was rewritten. The candidate passed the series, TOC, symbols
and offset table checks. Its compressed SHA-256 was
`6ecc86d0209f660c9abe6057b5503b950044438b12af5755bc04c8cd6a608e4c`.

The single closed index was replaced atomically on the NFS server after checking
the live bytes, inode and directory contents again. UID, GID and mode were
preserved. No retention settings or workload images changed. At 14:55:02 the
compactor reported its first success after 2,255 recorded failures and rewrote
the table normally. Do not copy the old object back over a later generation.
A subsequent check of 15 compressed TSDB indexes verified 70,307 series with
zero CRC mismatches. This does not verify all chunk bodies or establish the
cause of the bit change. The failure alert uses a trailing 15-minute window.
