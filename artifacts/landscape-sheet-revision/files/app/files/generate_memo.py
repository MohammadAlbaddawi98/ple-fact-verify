from docx import Document
from docx.shared import Inches, Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH

def create_memo():
    doc = Document()
    
    # Memo Header
    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run('MEMORANDUM')
    run.bold = True
    run.font.size = Pt(16)
    
    doc.add_paragraph(f'DATE:\t\tOctober 31, 2026')
    doc.add_paragraph(f'TO:\t\tGarrett Nokes, Callaway Land Partners')
    doc.add_paragraph(f'FROM:\t\tMax Braddock, Sundial Engineering & Survey')
    doc.add_paragraph(f'SUBJECT:\tDesert Sage Ranch Phase 3 — 11/30 Resubmittal and Landscape Revisions')
    
    doc.add_paragraph('_' * 60)
    
    doc.add_paragraph('\nGarrett,')
    
    doc.add_paragraph(
        'We have evaluated the L-4 street tree revision and the 11/30/2026 resubmittal target for Phase 3. '
        'We can commit to the 11/30 delivery date to Yeoman for the resubmittal, provided we immediately '
        'execute the coordination items identified below.'
    )
    
    doc.add_paragraph('Landscape Compliance Revisions (L-2 & L-4)', style='List Bullet')
    doc.add_paragraph(
        'Per your direction, we are treating the tree count correction and the turf classification as clerical redlines. '
        'The Public Works comment L-4 requires an increase in the street frontage tree count from the 58 trees '
        'shown to 208 trees (1 tree per 20 linear feet). We are incorporating this into the revised L-2 streetscape plan. '
        'Additionally, per Adrienne Vogel’s memo dated 10/20, we are maintaining the existing turf layout and compliance '
        'note on L-1, asserting the single-family residential exemption from the AB 356 nonfunctional turf prohibition.',
        style='List Bullet 2'
    )
    
    doc.add_paragraph('Dry Utility and Appurtenance Coordination', style='List Bullet')
    doc.add_paragraph(
        'The primary constraint is the 20-foot wide dry utility easement along the north boundary (Windmill Ln). '
        'The joint trench (JT-A) and storm drain (Line A) occupy the same corridor as the required 128 trees for this frontage. '
        'Ocotillo is currently drafting the placement to ensure all 208 trees maintain the required 10-foot clearance '
        'from the five transformer pads and four telecom pedestals in the corridor. We are coordinating with Sagebrush '
        'Utility Design to verify separations from the underground conduits.',
        style='List Bullet 2'
    )
    
    doc.add_paragraph('Irrigation Demand and Metering', style='List Bullet')
    doc.add_paragraph(
        'The addition of 150 trees increases the annual irrigation demand by approximately 0.92 acre-feet/year, '
        'bringing the Phase 3 total to 4.20 acre-feet/year. We are updating the Irrigation Demand Worksheet and '
        'confirming that the 1.5-inch POC meter at Parcel A has sufficient capacity for this increased load. '
        'No upsizing is anticipated at this time.',
        style='List Bullet 2'
    )
    
    doc.add_paragraph('Project Schedule and TAB Status', style='List Bullet')
    doc.add_paragraph(
        'To hold the 11/30 resubmittal and the 12/18 recordation target, we must finalize the landscape sheets '
        'internally by 11/22. We will frame these changes as compliance corrections to avoid a return to the '
        'Enterprise TAB, as any material change would risk the recordation date. We will confirm this approach '
        'with Comprehensive Planning by 11/10.',
        style='List Bullet 2'
    )
    
    doc.add_paragraph('\nWhat has to happen first:')
    p = doc.add_paragraph('1. Finalize the L-2 redline to clear all dry utility appurtenances (Target: 11/06).', style='List Number')
    p = doc.add_paragraph('2. Sagebrush Utility Design review and sign-off on tree separations (Target: 11/10).', style='List Number')
    p = doc.add_paragraph('3. Update the Irrigation Demand Worksheet and verify meter capacity (Target: 11/13).', style='List Number')
    p = doc.add_paragraph('4. Assemble the resubmittal package including the legal justification for L-2.', style='List Number')
    
    doc.add_paragraph('\nPlease contact me if you have any questions or require further clarification.')
    
    doc.add_paragraph('\nRegards,')
    doc.add_paragraph('\n\nMax Braddock, PM')
    doc.add_paragraph('Sundial Engineering & Survey')
    
    doc.save('output/memo_to_callaway.docx')

if __name__ == "__main__":
    create_memo()
