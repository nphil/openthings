/* WSM02 v117: Wi-Fi commit and rollback that never lose a working network. Included by admin_v112.h.
 *
 * What changed against 116:
 *  - The stock saver (0x562D6) and the stock slot helpers (0x56144 put, 0x5601C delete) are not called any more.
 *    They read the table (item 0x126) again and write an all-zero table when that read fails. 117 changes the table
 *    it has already read and checked, writes it, reads it back and compares, and only then touches the single
 *    items (9, 0xA, 0x1B, and 0x18, the cached key of item 9) the stock join falls back to.
 *  - A move is never undone by deleting a slot. A new network that failed is demoted (priorities 1 and 2 swap),
 *    a slot that was replaced in place gets its old content back exactly (also its IP, with the cached WPA key
 *    cleared like the stock does when a password changes). A Bluetooth move keeps the credentials that were just
 *    tested when there is no proven older password to go back to.
 *  - The trial record (item 0x1F4, magic 'YWF2', 172 bytes) holds a fingerprint of ssid and password. Settle
 *    tells "the table never took the change" (power cut between arming and the table write: the slot does not
 *    hold the fingerprint) from "committed" without guessing.
 *  - The proof time of the last admin operation (Wi-Fi change, re-key) is stored (item 0x1F5, 'YAS1') when the
 *    operation is consumed, before it acts: a reboot inside the clock window cannot replay it. One flash write per
 *    operation, none otherwise.
 *
 * Trial record: 0 magic, 4 proof time, 8 tries, 9 ssid length, 10 flags (bit 0: backup of the slot that was
 * replaced in place, bit 1: Bluetooth move), 11 priority that slot had, 12 ssid (32), 44 fingerprint, 48 backup
 * slot (0x6C), 156 backup IP (16). */
enum {
    V117_STAMP_ITEM = 0x1F5,
    V117_STAMP_BYTES = 12,
    V117_PSK_AT = 0x21C,
    V117_PSK_BYTES = 0x50,
    V117_IP_AT = 0x3AC,
    V117_R_FP = 44,
    V117_R_SLOT = 48,
    V117_R_IP = 48 + V115_SLOT_BYTES
};
#define V117_STAMP_MAGIC 0x31534159u /* 'Y','A','S','1' */

/* Writes buf to item and reads it back into chk: 0 only when flash holds exactly buf. */
V112_FN static int v117_wr(uint32_t item, const void *buf, uint32_t len, uint8_t *chk) {
    return (CALL_DB_SET(item, buf, len) == 0 && CALL_DB_GET(item, chk, len) == 0 &&
            v115_same((const uint8_t *)buf, chk, len) != 0u)
               ? 0
               : -1;
}

V112_FN static void v117_stamps(volatile yow_state_t *st) {
    uint32_t b[3];
    if (st->wf_pad[0] == 0u && CALL_DB_GET(V117_STAMP_ITEM, b, V117_STAMP_BYTES) == 0 && b[0] == V117_STAMP_MAGIC) {
        if (b[1] > st->wf_ts) {
            st->wf_ts = b[1];
        }
        if (b[2] > st->rk_ts) {
            st->rk_ts = b[2];
        }
        st->wf_pad[0] = 1u;
    }
}

V112_FN static int v117_stamp_save(volatile yow_state_t *st) {
    uint32_t b[3];
    uint32_t c[3];
    b[0] = V117_STAMP_MAGIC;
    b[1] = st->wf_ts;
    b[2] = st->rk_ts;
    int rc = v117_wr(V117_STAMP_ITEM, b, V117_STAMP_BYTES, (uint8_t *)c);
    if (rc == 0) {
        st->wf_pad[0] = 1u;
    }
    return rc;
}

/* Fingerprint of a slot's ssid and password (a slot and the cfg block share the layout): the low 32 bits of
 * SipHash-2-4 under a zero key. It tells slots apart, it protects nothing. 0 for a slot without a valid ssid. */
V112_FN static uint32_t v117_fp(const uint8_t *c) {
    uint8_t m[2 + 32 + 64];
    uint8_t k[16];
    uint32_t sl = v104_rd_u32(c + 0x20);
    uint32_t pl = v104_rd_u32(c + 0x64);
    if (sl - 1u >= 32u || pl > 64u) {
        return 0u;
    }
    v115_zero(k, 16u);
    m[0] = (uint8_t)sl;
    for (uint32_t i = 0; i < sl; i++) {
        m[1u + i] = c[i];
    }
    m[1u + sl] = (uint8_t)pl;
    for (uint32_t i = 0; i < pl; i++) {
        m[2u + sl + i] = c[0x24u + i];
    }
    uint32_t fp = (uint32_t)v104_siphash24(k, m, 2u + sl + pl);
    v115_zero(m, sizeof(m));
    return fp;
}

/* Slot n of table t gets slot content and IP; its cached WPA key goes (it belongs to the old password). */
V112_FN static void v117_set(uint8_t *t, uint32_t n, const uint8_t *slot, const uint8_t *ip) {
    for (uint32_t i = 0; i < V115_SLOT_BYTES; i++) {
        t[n * V115_SLOT_BYTES + i] = slot[i];
    }
    for (uint32_t i = 0; i < 16u; i++) {
        t[V117_IP_AT + n * 16u + i] = ip[i];
    }
    v115_zero(t + V117_PSK_AT + n * V117_PSK_BYTES, V117_PSK_BYTES);
}

/* The stock put (0x56144) on the table in memory: slot n becomes priority 1, the ones ahead of it move down. */
V112_FN static void v117_put(uint8_t *t, uint32_t n, const uint8_t *slot, const uint8_t *ip) {
    uint8_t old = t[V115_PRIO_AT + n];
    if (old == 0u) {
        for (uint32_t i = 0; i < (uint32_t)V115_SLOTS; i++) {
            if (t[V115_PRIO_AT + i] != 0u) {
                old++;
            }
        }
        old++;
    }
    v117_set(t, n, slot, ip);
    for (uint32_t j = 0; j < (uint32_t)V115_SLOTS; j++) {
        uint8_t *p = t + V115_PRIO_AT + j;
        if (j != n && *p != 0u && *p < old) {
            (*p)++;
        }
    }
    t[V115_PRIO_AT + n] = 1u;
}

/* Where the stock put would store a network: its own slot, else an empty one, else the lowest priority. */
V112_FN static uint32_t v117_pick(const uint8_t *t, int same) {
    if (same >= 0) {
        return (uint32_t)same;
    }
    uint32_t best = 0;
    for (uint32_t i = 0; i < (uint32_t)V115_SLOTS; i++) {
        if (t[V115_PRIO_AT + i] == 0u) {
            return i;
        }
        if (t[V115_PRIO_AT + i] > t[V115_PRIO_AT + best]) {
            best = i;
        }
    }
    return best;
}

/* Item 9 (the single stock config the join falls back to) and item 0xA (its IP) follow the priority 1 slot; the
 * cached key of item 9 (0x18) is erased because it belongs to the old config. */
V112_FN static void v117_mirror(const uint8_t *t) {
    int first = v115_find(t, 0, 0u);
    if (first >= 0) {
        CALL_V117_ERASE(0x18u);
        CALL_DB_SET(9u, t + (uint32_t)first * V115_SLOT_BYTES, V115_SLOT_BYTES);
        CALL_DB_SET(0xAu, t + V117_IP_AT + (uint32_t)first * 16u, 16u);
    }
}

/* Commit a tested network (cfg) into table t, which the caller has just read. 0 when flash holds it, else
 * V112_RK_WRITE. Nothing is deleted and nothing is written before the trial record is armed and verified. */
V112_FN static int v117_commit(uint8_t *cfg, uint8_t *t, uint32_t ts, uint32_t ble) {
    uint32_t w[V115_TRIAL_BYTES / 4u];
    uint8_t *r = (uint8_t *)w;
    uint32_t sl = v104_rd_u32(cfg + 0x20);
    int rc = V112_RK_WRITE;
    uint8_t *chk = CALL_MALLOC(V115_TABLE_BYTES);
    if (chk == 0) {
        return rc;
    }
    if (v115_find(t, 0, 0u) >= 0 && sl - 1u < 32u &&
        !(CALL_DB_GET(V115_TRIAL_ITEM, r, V115_TRIAL_BYTES) == 0 && w[0] == V115_TRIAL_MAGIC)) {
        int same = v115_find(t, cfg, sl);
        uint32_t n = v117_pick(t, same);
        v115_zero(r, V115_TRIAL_BYTES);
        w[0] = V115_TRIAL_MAGIC;
        w[1] = ts;
        r[9] = (uint8_t)sl;
        r[10] = (uint8_t)(ble << 1);
        for (uint32_t i = 0; i < sl; i++) {
            r[12u + i] = cfg[i];
        }
        w[V117_R_FP / 4u] = v117_fp(cfg);
        if (same >= 0) {
            r[10] |= 1u;
            r[11] = t[V115_PRIO_AT + (uint32_t)same];
            for (uint32_t i = 0; i < V115_SLOT_BYTES; i++) {
                r[V117_R_SLOT + i] = t[(uint32_t)same * V115_SLOT_BYTES + i];
            }
            for (uint32_t i = 0; i < 16u; i++) {
                r[V117_R_IP + i] = t[V117_IP_AT + (uint32_t)same * 16u + i];
            }
        }
        if (v117_wr(V115_TRIAL_ITEM, r, V115_TRIAL_BYTES, chk) == 0) {
            v117_put(t, n, cfg, cfg + 0xAD);
            if (v117_wr(V115_TABLE_ITEM, t, V115_TABLE_BYTES, chk) == 0) {
                v117_mirror(t);
                CALL_DB_SET(0x1Bu, cfg + 0x100, 4u);
                rc = 0;
            }
            /* else the trial stays armed: settle reads the table and decides */
        }
    }
    v115_zero(r, V115_TRIAL_BYTES);
    v115_zero(chk, V115_TABLE_BYTES);
    CALL_FREE(chk);
    return rc;
}

/* Successful WPP probe. A new installation has no network to lose, the stock saver stays for it. For a move,
 * return a correlation stamp in the otherwise unused final word. */
V112_FN void yow_v116_ble_save(uint8_t *cfg, uint8_t *out) {
    uint8_t *table = CALL_MALLOC(V115_TABLE_BYTES);
    out[0x45] = 3u;
    if (table == 0) {
        return;
    }
    if (((v115_int_fn_t)0x55e39u)() == 0) {
        CALL_V115_SAVE(cfg);
        if (CALL_DB_GET(V115_TABLE_ITEM, table, V115_TABLE_BYTES) == 0) {
            int first = v115_find(table, 0, 0u);
            if (first >= 0 && v115_same(table + (uint32_t)first * V115_SLOT_BYTES, cfg, V115_SLOT_BYTES)) {
                out[0x45] = 0u;
            }
        }
    } else if (CALL_DB_GET(V115_TABLE_ITEM, table, V115_TABLE_BYTES) == 0) {
        uint32_t stamp = (CALL_TICK() & 0x3fffffffu) | 0x80000000u;
        if (v117_commit(cfg, table, stamp, 1u) == 0) {
            v104_wr_u32(out + 0x48, stamp);
            out[0x45] = 0u;
        }
    }
    v115_zero(table, V115_TABLE_BYTES);
    CALL_FREE(table);
}

/* 0 = no trial, 1 = sync again (Wi-Fi released), 2 = trial still running */
V112_FN static int v115_settle(volatile yow_state_t *st, int sync_rc) {
    uint32_t w[V115_TRIAL_BYTES / 4u];
    uint8_t *r = (uint8_t *)w;
    if (CALL_DB_GET(V115_TRIAL_ITEM, r, V115_TRIAL_BYTES) != 0 || w[0] != V115_TRIAL_MAGIC) {
        return 0;
    }
    uint8_t *t = CALL_MALLOC(V115_TABLE_BYTES);
    uint8_t *chk = CALL_MALLOC(V115_TABLE_BYTES);
    int rc = 2;
    if (t != 0 && chk != 0 && CALL_DB_GET(V115_TABLE_ITEM, t, V115_TABLE_BYTES) == 0) {
        uint32_t sl = r[9];
        int idx = (sl - 1u < 32u) ? v115_find(t, r + 12, sl) : -1;
        int first = v115_find(t, 0, 0u);
        uint8_t code = V112_RK_OK;
        uint8_t fix = 0u;
        uint8_t wait = 0u;
        if (idx < 0 || v117_fp(t + (uint32_t)idx * V115_SLOT_BYTES) != w[V117_R_FP / 4u]) {
            code = V112_RK_WRITE; /* the table never took the change: nothing to undo */
        } else if (first != idx) {
            code = V115_WF_LOST;
            fix = 1u;
        } else if (sync_rc != 0) {
            if ((uint32_t)r[8] + 1u < (uint32_t)V115_TRIES) {
                r[8]++;
                CALL_DB_SET(V115_TRIAL_ITEM, r, V115_TRIAL_BYTES);
                wait = 1u;
            } else {
                code = V115_WF_HUB;
                fix = 1u;
            }
        }
        if (wait == 0u) {
            uint8_t changed = 0u;
            uint8_t *pr = t + V115_PRIO_AT;
            if (fix != 0u) {
                if ((r[10] & 1u) != 0u) {
                    if ((r[10] & 2u) == 0u) {
                        /* the old password worked before this move: it gets its slot back exactly */
                        uint8_t now = pr[idx];
                        v117_set(t, (uint32_t)idx, r + V117_R_SLOT, r + V117_R_IP);
                        if (now == 1u) {
                            uint8_t po = r[11];
                            for (uint32_t j = 0; j < (uint32_t)V115_SLOTS; j++) {
                                if ((int)j != idx && pr[j] >= 2u && pr[j] <= po) {
                                    pr[j]--;
                                }
                            }
                            pr[idx] = po;
                        }
                        changed = 1u;
                    } /* else a Bluetooth move keeps the credentials that were just tested */
                } else if (pr[idx] == 1u) {
                    for (uint32_t j = 0; j < (uint32_t)V115_SLOTS; j++) {
                        if (pr[j] == 2u) {
                            pr[j] = 1u;
                            pr[idx] = 2u;
                            changed = 1u;
                            break;
                        }
                    }
                }
            }
            if (changed == 0u || v117_wr(V115_TABLE_ITEM, t, V115_TABLE_BYTES, chk) == 0) {
                if (changed != 0u || fix != 0u) {
                    v117_mirror(t);
                }
                uint32_t ts = w[1];
                v115_zero(r, V115_TRIAL_BYTES);
                CALL_DB_SET(V115_TRIAL_ITEM, r, V115_TRIAL_BYTES);
                v115_note(st, code, 0u, 0u, ts);
                rc = 0;
                if (changed != 0u && code == V115_WF_HUB) {
                    CALL_V115_RELEASE();
                    CALL_V115_DEINIT();
                    rc = 1;
                }
            }
        }
    }
    v115_zero(r, V115_TRIAL_BYTES);
    if (t != 0) {
        v115_zero(t, V115_TABLE_BYTES);
        CALL_FREE(t);
    }
    if (chk != 0) {
        v115_zero(chk, V115_TABLE_BYTES);
        CALL_FREE(chk);
    }
    return rc;
}
