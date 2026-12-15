"""Official Truckstop reference values, transcribed from developer.truckstop.com reference tables
(Equipment Types, Equipment Options, Commodities, Transportation Modes, Freight Class).
Source pages: /reference/equipment-types, /equipment-options, /commodities, /transportation-modes, /freight-class.
"""

EQUIPMENT_TYPES = [
    (1, "2F", "Two 24 or 28 Foot Flatbeds"), (2, "ANIM", "Animal Carrier"), (3, "AUTO", "Auto Carrier"),
    (4, "B-TR", "B-Train/Supertrain (Canada Only)"), (5, "BELT", "Conveyor Belt"), (6, "BOAT", "Boat Hauling Trailer"),
    (7, "CH", "Convertible Hopper"), (8, "CONT", "Container Trailer"), (9, "DD", "Double Drop"), (10, "DUMP", "Dump Trucks"),
    (11, "ENDP", "End Dump"), (12, "F", "Flatbed"), (13, "FEXT", "Stretch Trailers or Extendable Flatbed"),
    (14, "FINT", "Flatbed Intermodal"), (15, "FO", "Flatbed Over-Dimensional"), (16, "FSD", "Flatbed or Step Deck"),
    (17, "FVR", "Flatbed, Van, or Reefer"), (18, "FWS", "Flatbed with sides"), (19, "HOPP", "Hopper Bottom"),
    (20, "HS", "Hot Shot"), (21, "HTU", "Haul and Tow Unit"), (22, "LAF", "Landoll Flatbed"), (23, "LB", "Lowboy"),
    (24, "LBO", "Lowboy Over Dimensional"), (25, "LDOT", "Load-Out"), (26, "LIVE", "Live Bottom Trailer"),
    (27, "MAXI", "Maxi or Double Flat Trailers"), (28, "MBHM", "Mobile Home"), (29, "PNEU", "Pneumatic"),
    (30, "PO", "Power Only (Tow-Away)"), (31, "R", "Refrigerated (Reefer)"),
    (32, "RGN", "Removable Goose Neck & Multi-Axle Heavy Haulers"), (33, "RGNE", "RGN Extendable"),
    (34, "RINT", "Refrigerated Intermodal"), (35, "ROLL", "Roll Top Conestoga"),
    (36, "RPD", "Refrigerated Carrier with Plant Decking"), (37, "SD", "Step Deck"), (38, "SDL", "Step Deck with Loading Ramps"),
    (39, "SDO", "Step Deck Over-Dimensional Loads"), (40, "SPEC", "Unspecified Specialized Trailers"),
    (41, "SV", "Straight Van"), (42, "TANK", "Tanker"), (43, "V", "Van"), (44, "V-OT", "Open Top Van"),
    (45, "VB", "Blanket Wrap Van"), (46, "CV", "Curtain Van"), (47, "VCAR", "Cargo Vans (1 Ton Capacity)"),
    (48, "VF", "Flatbed or Van"), (49, "VINT", "Van Intermodal"), (50, "VIV", "Vented Insulated Van"),
    (51, "VLG", "Van with Liftgate"), (52, "VM", "Moving Van"), (53, "VR", "Van or Reefer"), (54, "VV", "Vented Van"),
    (55, "WALK", "Walking Floor"), (56, "VVR", "Vented Van or Refrigerated"),
    (57, "VIVR", "Vented Insulated Van or Refrigerated"), (58, "VA", "Van Air-Ride"), (59, "FA", "Flatbed Air-Ride"),
    (60, "FV", "Van or Flatbed"), (61, "FRV", "Flatbed, Van, or Reefer"), (62, "FSDV", "Flatbed, Step Deck, or Van"),
    (63, "FVVR", "Flatbed, Vented Van, or Reefer"), (64, "VRDD", "Van, Reefer, or Double Drop"),
    (65, "FVV", "Flatbed or Vented Van"), (66, "SDRG", "Step Deck or Removable Gooseneck"),
    (67, "VRF", "Van, Flatbed, or Reefer"), (68, "RVF", "Van, Flatbed, or Reefer (Reefer)"),
    (69, "RFV", "Van, Flatbed, or Reefer (Refrigerated)"), (70, "RV", "Van or Reefer (Refrigerated)"),
    (71, "SPV", "Cargo/Small/Sprinter Van"), (72, "SDC", "Step Deck Conestoga"), (73, "SDE", "Step Deck Extendable"),
    (74, "DA", "Drive Away"), (75, "DDE", "Double Drop Extendable"), (76, "VRF2", "Van, Flatbed, or Reefer (alt)"),
    (77, "BEAM", "Beam"), (78, "CONG", "Conestoga"), (79, "BDMP", "Belly Dump"),
]

EQUIPMENT_OPTIONS = [(1, "T", "Tarp"), (2, "Z", "Hazmat"), (3, "X", "Pallet Exchange"), (5, "2", "Team"), (11, "!", "Expedited")]

COMMODITIES = [
    (1, "Advertising Materials/Books/Magazines"), (2, "Aggregate"), (3, "Agricultural Machinery and Implements"),
    (4, "Air Conditioning Equipment Parts"), (5, "Alcoholic Beverages/Beer Wine/Spirits"),
    (6, "Aluminum, Plate, Sheet, Coil and Ingots"), (7, "Ammunition, Small Arms, Sporting"), (8, "Apparel, Wearing"),
    (9, "Appliances, Household, Electric"), (10, "Asphalt Products"), (11, "Auto Parts and Accessories"),
    (12, "Bagged Goods, Cement, Fertilizer, etc."), (13, "Batteries, Dry Cell"), (14, "Bolts, Nuts and Screws"),
    (15, "Cement Bulk or Bags"), (16, "Carpet/Floor Coverings"), (17, "Chemicals (dry) in cases or bags"),
    (18, "Chemicals (liquid) in metal cans or drums"), (19, "Construction Machinery (new)"),
    (20, "Contractors Equipment (new)"), (23, "Engines/Motors all types"), (24, "Flammables and Explosives"),
    (25, "Food Products (non-perishable)"), (26, "Frozen Foods"), (27, "Generators, Home and Farm"), (28, "Grain"),
    (30, "Household Appliances"), (31, "Insecticides (Not Bagged)"), (32, "Instruments (Electrical/Musical)"),
    (33, "Instruments (Scientific)"), (34, "Instruments (Surgical)"), (35, "Kraft Paper and Newsprint in Rolls"),
    (36, "Laboratory Equipment"), (37, "Lamps and Lighting Fixtures"), (38, "Leathers, Finished"), (39, "Lubricants"),
    (40, "Lumber"), (41, "Machine Parts"), (42, "Machinery Used or Reconditioned"), (43, "Machinery New - All Types"),
    (44, "Masonry"), (45, "Motorcycles, Boxed/Crated"), (46, "Furniture"), (47, "New Approved General Merchandise"),
    (48, "Oil Field/Refinery Equipment"), (49, "Oil Refinery Equipment"), (51, "Pumps, Industrial"),
    (52, "Railroad Equipment and Rolling Stock"), (53, "Refrigeration Equipment"), (54, "Rubber Products"), (55, "Slag"),
    (56, "Smoking Supplies"), (57, "Steel Pipe"), (58, "Steel Processing Equipment"), (59, "Steel, Plate, Sheet and Coils"),
    (60, "Tile, Non-Ceramic, Non-Marble"), (61, "Tractors, Supplies and Parts"), (62, "Transformers (Industrial)"),
    (63, "Used Machines"), (64, "Used Merchandise"), (69, "Cotton and Textiles/Fabric (excluding garments)"),
    (70, "Sundries (excluding Narcotics or Pharmaceuticals)"), (71, "Hospital Supplies (Excluding and Pharmaceuticals)"),
    (72, "Fresh Produce"), (75, "General Goods"), (76, "Steel Products"), (77, "Aluminum Products"), (78, "Wood Products"),
    (79, "Iron Products"), (80, "Copper Products"), (81, "Plastic Products"), (82, "Concrete Products"),
    (83, "Roofing Products"), (84, "Building Products"), (85, "Siding Products"), (86, "Flooring Products"),
    (87, "Insulation Products"), (88, "Wallboard"), (89, "Reels"), (90, "Decking Products"), (91, "Paneling Products"),
    (92, "Foam Products"), (93, "Fencing"), (94, "Brick"), (95, "Pavers"), (96, "Stone"), (97, "Conveyor Systems"),
    (98, "Hay"), (99, "Crane Mats"), (100, "Clay Products"), (101, "Storage Pods/Containers"), (102, "Mulch"),
    (103, "Sod"), (104, "Scaffolding"), (105, "Salt"), (106, "Marble"), (107, "Lime"), (108, "Graphite"),
    (109, "Magnesium"), (110, "Zinc"),
]

TRANSPORTATION_MODES = {1: "TL", 2: "LTL", 3: "IM", 4: "PTL", 5: "D", 6: "PRC", 7: "AIR", 8: "W", 9: "O"}

EQUIPMENT_BY_ID = {i: (c, d) for i, c, d in EQUIPMENT_TYPES}
COMMODITY_BY_ID = {i: n for i, n in COMMODITIES}
OPTION_BY_ID = {i: (c, d) for i, c, d in EQUIPMENT_OPTIONS}

# Default synonym -> equipment type id. Editable at runtime via the mapping config (never sent as free strings).
DEFAULT_EQUIPMENT_SYNONYMS = {
    "van": 43, "dry van": 43, "dryvan": 43, "53 van": 43, "53' van": 43, "53ft van": 43, "53' dry van": 43, "dv": 43,
    "v": 43, "box truck": 41, "straight truck": 41, "straight van": 41, "sprinter": 71, "sprinter van": 71, "cargo van": 71,
    "reefer": 31, "refrigerated": 31, "temp controlled": 31, "temperature controlled": 31, "r": 31,
    "flatbed": 12, "flat bed": 12, "flat": 12, "fb": 12, "f": 12, "step deck": 37, "stepdeck": 37, "step-deck": 37, "sd": 37,
    "double drop": 9, "lowboy": 23, "rgn": 32, "removable gooseneck": 32, "conestoga": 78, "conestoga flatbed": 78,
    "hot shot": 20, "hotshot": 20, "power only": 30, "tanker": 42, "tank": 42, "dump": 10, "dump truck": 10,
    "hopper": 19, "hopper bottom": 19, "container": 8, "van or reefer": 53, "flatbed or van": 48,
    "van with liftgate": 51, "liftgate van": 51, "curtain van": 46, "curtainside": 46, "moving van": 52,
    "walking floor": 55, "auto carrier": 3, "car hauler": 3, "maxi": 27, "landoll": 22,
    # lumber / steel shipper wording: axle configurations of a flatbed, and "tarps" meaning a tarped flatbed
    "tandem": 12, "tandem flatbed": 12, "tri-axle": 12, "triaxle": 12, "tri axle": 12, "tri-axle flatbed": 12,
    "tarps": 12, "tarped": 12, "tarped flatbed": 12, "flatbed truck": 12, "flatbed trucks": 12,
    "over the road van": 43, "otr van": 43, "full dryvan": 43, "full dry van": 43, "ftl van": 43, "dry van trailer": 43,
    "stepdeck trailer": 37, "drop deck": 37, "dropdeck": 37, "single drop": 37, "curtain side": 46, "curtainsider": 46,
}

DEFAULT_COMMODITY_SYNONYMS = {
    "general freight": 75, "general goods": 75, "general merchandise": 47, "freight all kinds": 75, "fak": 75,
    "lumber": 40, "steel": 76, "steel coils": 59, "steel pipe": 57, "aluminum": 77, "machinery": 43, "machine parts": 41,
    "furniture": 46, "frozen food": 26, "frozen foods": 26, "produce": 72, "fresh produce": 72, "grain": 28,
    "auto parts": 11, "appliances": 9, "building materials": 84, "plastic": 81, "plastics": 81, "brick": 94,
    "stone": 96, "salt": 105, "hay": 98, "mulch": 102, "food": 25, "non-perishable food": 25, "tires": 54,
    "rubber": 54, "paper": 35, "pallets": 75, "palletized freight": 75, "electronics": 70, "textiles": 69,
    # common wording in shipper emails
    "dry goods": 75, "boxes": 75, "boxed goods": 75, "consumer goods": 75, "retail goods": 75, "mixed freight": 75,
    "canned goods": 25, "canned food": 25, "groceries": 25, "grocery": 25, "snacks": 25, "food products": 25,
    "frozen": 26, "ice cream": 26, "beer": 5, "wine": 5, "liquor": 5, "spirits": 5,
    "apparel": 8, "clothing": 8, "garments": 8, "books": 1, "magazines": 1, "printed materials": 1,
    "fabric": 69, "cotton": 69, "cardboard": 35, "newsprint": 35, "kraft paper": 35,
    "steel beams": 76, "rebar": 76, "coils": 59, "pipe": 57, "lumber products": 40, "plywood": 78, "osb": 78,
    "timber": 40, "wood": 78, "logs": 40, "tile": 60, "roofing": 83, "shingles": 83, "drywall": 88, "insulation": 87,
    "flooring": 86, "carpet": 16, "concrete": 82, "cement": 15, "fertilizer": 12, "bagged goods": 12, "seed": 28,
    "corn": 28, "wheat": 28, "soybeans": 28, "batteries": 13, "engines": 23, "motors": 23, "generators": 27,
    "tractors": 61, "heavy equipment": 19, "construction equipment": 19, "auto": 11, "car parts": 11,
    "motorcycles": 45, "household goods": 64, "used goods": 64, "chemicals": 17, "lubricants": 39, "motor oil": 39,
    "medical supplies": 71, "hospital supplies": 71, "lighting": 37, "lamps": 37, "plastic products": 81,
    "foam": 92, "fencing": 93, "pavers": 95, "marble": 106, "sod": 103, "containers": 101,
}
