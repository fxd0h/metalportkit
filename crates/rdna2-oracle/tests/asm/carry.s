; wave64
	v_lshlrev_b32 v10, 2, v0
	v_add_co_u32 v1, vcc, 0xfffffff0, v0
	v_add_co_ci_u32 v2, vcc, 0, 0, vcc
	v_sub_co_u32 v3, vcc, 5, v0
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
