; wave64
	v_lshlrev_b32 v10, 2, v0
	v_lshlrev_b32 v4, 2, v0
	ds_write_b32 v4, v0
	s_waitcnt lgkmcnt(0)
	s_barrier
	v_sub_nc_u32 v5, 63, v0
	v_lshlrev_b32 v5, 2, v5
	ds_read_b32 v1, v5
	s_waitcnt lgkmcnt(0)
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
