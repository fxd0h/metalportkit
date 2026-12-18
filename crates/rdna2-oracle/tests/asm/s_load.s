; wave64
	v_lshlrev_b32 v10, 2, v0
	s_load_dwordx2 s[4:5], s[0:1], 0x1000
	s_waitcnt lgkmcnt(0)
	v_mov_b32 v1, s4
	v_mov_b32 v2, s5
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
