; wave64
	v_lshlrev_b32 v10, 2, v0
	v_bfe_u32 v1, v0, 2, 3
	v_bcnt_u32_b32 v2, v0, 0
	v_lshl_or_b32 v3, v0, 4, 1
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
