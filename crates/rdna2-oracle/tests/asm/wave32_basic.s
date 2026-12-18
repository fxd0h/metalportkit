; wave32
	v_lshlrev_b32 v10, 2, v0
	v_cmp_gt_u32 vcc_lo, 8, v0
	v_cndmask_b32 v1, 0, 1, vcc_lo
	v_mov_b32 v2, vcc_lo
	s_mov_b32 s4, exec_lo
	v_mov_b32 v3, s4
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
