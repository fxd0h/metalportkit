; wave64
	v_lshlrev_b32 v10, 2, v0
	s_mov_b32 s4, 0
	s_mov_b32 s5, 10
	s_add_u32 s4, s4, s5
	s_sub_u32 s5, s5, 1
	s_cmp_lg_u32 s5, 0
	s_cbranch_scc1 -4
	v_mov_b32 v1, s4
	s_lshl_b64 s[6:7], 3, 33
	v_mov_b32 v2, s7
	s_mov_b32 s9, 0x80008
	s_bfe_u32 s8, 0xabcd1234, s9
	v_mov_b32 v3, s8
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
