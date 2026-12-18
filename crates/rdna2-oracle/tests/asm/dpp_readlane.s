; wave64
	v_lshlrev_b32 v10, 2, v0
	v_mov_b32 v1, v0
	v_mov_b32_dpp v2, v1 row_shr:1 row_mask:0xf bank_mask:0xf bound_ctrl:1
	v_readlane_b32 s6, v0, 5
	v_mov_b32 v3, s6
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
