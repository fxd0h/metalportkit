; wave64
	v_lshlrev_b32 v10, 2, v0
	v_cmp_lt_u32 vcc, 31, v0
	v_cndmask_b32 v1, 100, v0, vcc
	s_mov_b64 s[4:5], vcc
	v_mov_b32 v2, s4
	v_mov_b32 v3, s5
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
