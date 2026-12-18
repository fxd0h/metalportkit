; wave64
	v_lshlrev_b32 v10, 2, v0
	s_mov_b32 s4, s0
	s_and_b32 s5, s1, 0xffff
	s_mov_b32 s6, 0x1000
	s_mov_b32 s7, 0x31014000
	v_lshlrev_b32 v4, 2, v0
	v_add_nc_u32 v5, 1000, v0
	buffer_store_dword v5, v4, s[4:7], 0 offen offset:2048
	s_waitcnt_vscnt null, 0x0
	buffer_load_dword v1, v4, s[4:7], 0 offen offset:2048
	s_waitcnt vmcnt(0)
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
