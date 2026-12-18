; wave64
	v_lshlrev_b32 v10, 2, v0
	v_mad_u32_u24 v1, v0, 3, 7
	v_sub_nc_u32 v2, 100, v0
	v_mul_lo_u32 v3, v0, v0
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
