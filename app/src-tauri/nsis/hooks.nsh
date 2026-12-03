!macro NSIS_HOOK_POSTINSTALL
  ; Register Windows Explorer right-click menu ("使用 MaskDesk 脱敏") for current user
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.docx\shell\MaskDesk" "" "使用 MaskDesk 脱敏"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.docx\shell\MaskDesk" "Icon" "$INSTDIR\maskdesk.exe,0"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.docx\shell\MaskDesk\command" "" '"$INSTDIR\maskdesk.exe" --open-file "%1"'

  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.xlsx\shell\MaskDesk" "" "使用 MaskDesk 脱敏"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.xlsx\shell\MaskDesk" "Icon" "$INSTDIR\maskdesk.exe,0"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.xlsx\shell\MaskDesk\command" "" '"$INSTDIR\maskdesk.exe" --open-file "%1"'

  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.pptx\shell\MaskDesk" "" "使用 MaskDesk 脱敏"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.pptx\shell\MaskDesk" "Icon" "$INSTDIR\maskdesk.exe,0"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.pptx\shell\MaskDesk\command" "" '"$INSTDIR\maskdesk.exe" --open-file "%1"'

  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.pdf\shell\MaskDesk" "" "使用 MaskDesk 脱敏"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.pdf\shell\MaskDesk" "Icon" "$INSTDIR\maskdesk.exe,0"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.pdf\shell\MaskDesk\command" "" '"$INSTDIR\maskdesk.exe" --open-file "%1"'

  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.png\shell\MaskDesk" "" "使用 MaskDesk 图片打码"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.png\shell\MaskDesk" "Icon" "$INSTDIR\maskdesk.exe,0"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.png\shell\MaskDesk\command" "" '"$INSTDIR\maskdesk.exe" --open-file "%1"'

  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.jpg\shell\MaskDesk" "" "使用 MaskDesk 图片打码"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.jpg\shell\MaskDesk" "Icon" "$INSTDIR\maskdesk.exe,0"
  WriteRegStr HKCU "Software\Classes\SystemFileAssociations\.jpg\shell\MaskDesk\command" "" '"$INSTDIR\maskdesk.exe" --open-file "%1"'
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  DeleteRegKey HKCU "Software\Classes\SystemFileAssociations\.docx\shell\MaskDesk"
  DeleteRegKey HKCU "Software\Classes\SystemFileAssociations\.xlsx\shell\MaskDesk"
  DeleteRegKey HKCU "Software\Classes\SystemFileAssociations\.pptx\shell\MaskDesk"
  DeleteRegKey HKCU "Software\Classes\SystemFileAssociations\.pdf\shell\MaskDesk"
  DeleteRegKey HKCU "Software\Classes\SystemFileAssociations\.png\shell\MaskDesk"
  DeleteRegKey HKCU "Software\Classes\SystemFileAssociations\.jpg\shell\MaskDesk"
!macroend
