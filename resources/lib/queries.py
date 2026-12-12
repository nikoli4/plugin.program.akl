# App Queries
AKL_UPDATE_VERSION = "UPDATE akl_version SET version=? WHERE app=?"
AKL_INSERT_MIGRATION = "INSERT OR REPLACE INTO akl_migrations (migration_file, applied_version, execution_date, applied) VALUES(?,?,?,?)"
AKL_SELECT_MIGRATIONS = "SELECT * FROM akl_migrations"

# Shared Queries
INSERT_METADATA = "INSERT INTO metadata (id,year,genre,developer,rating,plot,extra,finished) VALUES (?,?,?,?,?,?,?,?)"
INSERT_ASSET = "INSERT INTO assets (id, filepath, asset_type) VALUES (?,?,?)"
INSERT_ASSET_PATH = "INSERT INTO assetpaths (id, path, asset_type) VALUES (?,?,?)"
UPDATE_METADATA = "UPDATE metadata SET year=?, genre=?, developer=?, rating=?, plot=?, extra=?, finished=? WHERE id=?"
UPDATE_ASSET = "UPDATE assets SET filepath = ?, asset_type = ? WHERE id = ?"
UPDATE_ASSET_PATH = "UPDATE assetpaths SET path = ?, asset_type = ? WHERE id = ?"

SELECT_ITEM_ASSET_MAPPINGS = """
    SELECT am.* FROM assetmappings AS am
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    WHERE mm.metadata_id = ?
"""
INSERT_ASSET_MAPPING = "INSERT INTO assetmappings (id, mapped_asset_type, to_asset_type) VALUES (?,?,?)"
UPDATE_ASSET_MAPPING = "UPDATE assetmappings SET mapped_asset_type = ?, to_asset_type = ? WHERE id = ?"
INSERT_MAPPING_WITH_METADATA = "INSERT INTO metadata_assetmappings (metadata_id, assetmapping_id) VALUES (?,?)"
DELETE_ASSET_MAPPING = "DELETE FROM assetmappings WHERE id = ?"

# CATEGORIES
SELECT_CATEGORY = "SELECT * FROM vw_categories WHERE id = ?"
SELECT_CATEGORY_ASSETS = "SELECT * FROM vw_category_assets WHERE category_id = ?"
SELECT_CATEGORY_ASSETS = "SELECT * FROM vw_category_assets WHERE category_id = ?"
SELECT_CATEGORIES = "SELECT * FROM vw_categories ORDER BY m_name"
SELECT_ALL_CATEGORY_ASSETS = "SELECT * FROM vw_category_assets"
SELECT_ALL_CATEGORY_ASSET_MAPPINGS = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN categories AS c ON mm.metadata_id = c.metadata_id
"""
SELECT_ROOT_CATEGORIES = "SELECT * FROM vw_categories WHERE parent_id IS NULL ORDER BY m_name"
SELECT_ROOT_CATEGORY_ASSETS = "SELECT * FROM vw_category_assets WHERE parent_id IS NULL"
SELECT_ROOT_CATEGORY_ASSET_MAPPINGS = """
                                    SELECT am.*, mm.metadata_id FROM assetmappings AS am 
                                    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id 
                                    INNER JOIN categories AS c ON mm.metadata_id = c.metadata_id
                                    WHERE c.parent_id IS NULL
                                    """
SELECT_CATEGORIES_BY_PARENT = "SELECT * FROM vw_categories WHERE parent_id = ? ORDER BY m_name"
SELECT_CATEGORY_ASSETS_BY_PARENT = "SELECT * FROM vw_category_assets WHERE parent_id = ?"
SELECT_CATEGORY_ASSET_MAPPINGS_BY_PARENT = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am 
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id 
    INNER JOIN categories AS c ON mm.metadata_id = c.metadata_id
    WHERE c.parent_id = ?
    """

SELECT_CATEGORIES_BY_ROM = "SELECT c.* FROM vw_categories AS c INNER JOIN roms_in_category AS rc ON rc.category_id = c.id WHERE rc.rom_id = ?"
SELECT_CATEGORIES_ASSETS_BY_ROM = "SELECT ca.* FROM vw_category_assets AS ca INNER JOIN roms_in_category AS rc ON rc.category_id = ca.category_id WHERE rc.rom_id = ?"
SELECT_CATEGORY_ASSET_MAPPINGS_BY_ROM = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am 
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id 
    INNER JOIN categories AS c ON mm.metadata_id = c.metadata_id
    INNER JOIN roms_in_category AS rc ON rc.category_id = c.id WHERE rc.rom_id = ?
    """

INSERT_CATEGORY = "INSERT INTO categories (id,name,parent_id,metadata_id) VALUES (?,?,?,?)"
UPDATE_CATEGORY = "UPDATE categories SET name=? WHERE id =?"
INSERT_CATEGORY_ASSET = "INSERT INTO category_assets (category_id, asset_id) VALUES (?, ?)"
DELETE_CATEGORY = "DELETE FROM categories WHERE id = ?"

INSERT_ROM_IN_CATEGORY = "INSERT INTO roms_in_category (rom_id, category_id) VALUES (?,?)"
INSERT_ROM_IN_ROOT_CATEGORY = "INSERT INTO roms_in_category (rom_id, category_id) VALUES (?,NULL)"
REMOVE_ROM_FROM_CATEGORY = "DELETE FROM roms_in_category WHERE rom_id = ? AND category_id = ?"
REMOVE_ROMS_FROM_CATEGORY = "DELETE FROM roms_in_category WHERE category_id = ?"
UPDATE_CATEGORY_PARENT = "UPDATE categories SET parent_id = ? WHERE id = ?"

#
# ROMCollectionRepository -> ROM Sets from SQLite DB
#
COUNT_ROMCOLLECTIONS = "SELECT COUNT(*) as count FROM vw_romcollections"
SELECT_ROMCOLLECTION = "SELECT * FROM vw_romcollections WHERE id = ?"
SELECT_ROMCOLLECTIONS = "SELECT * FROM vw_romcollections ORDER BY m_name"
SELECT_ROOT_ROMCOLLECTIONS = "SELECT * FROM vw_romcollections WHERE parent_id IS NULL ORDER BY m_name"
SELECT_ROMCOLLECTIONS_BY_PARENT = "SELECT * FROM vw_romcollections WHERE parent_id = ? ORDER BY m_name"
SELECT_ROMCOLLECTIONS_BY_ROM = "SELECT rs.* FROM vw_romcollections AS rs INNER JOIN roms_in_romcollection AS rr ON rr.romcollection_id = rs.id WHERE rr.rom_id = ?"
SELECT_ROMCOLLECTIONS_BY_SOURCE = """
    SELECT rs.* FROM vw_romcollections AS rs
    WHERE rs.id IN (
        SELECT rr.romcollection_id FROM roms_in_romcollection AS rr
        INNER JOIN roms AS r ON rr.rom_id = r.id
        WHERE r.scanned_by_id = ?
    )
"""

SELECT_VCOLLECTION_TITLES = "SELECT DISTINCT(SUBSTR(UPPER(m_name), 1,1)) AS option_value FROM vw_roms"
SELECT_VCOLLECTION_GENRES = "SELECT DISTINCT(m_genre) AS option_value FROM vw_roms"
SELECT_VCOLLECTION_DEVELOPER = "SELECT DISTINCT(m_developer) AS option_value FROM vw_roms"
SELECT_VCOLLECTION_ESRB = "SELECT DISTINCT(esrb) AS option_value FROM vw_roms"
SELECT_VCOLLECTION_PEGI = "SELECT DISTINCT(pegi) AS option_value FROM vw_roms"
SELECT_VCOLLECTION_YEAR = "SELECT DISTINCT(m_year) AS option_value FROM vw_roms"
SELECT_VCOLLECTION_NPLAYERS = "SELECT DISTINCT(nplayers) AS option_value FROM vw_roms"
SELECT_VCOLLECTION_RATING = "SELECT DISTINCT(m_rating) AS option_value FROM vw_roms"

INSERT_ROMCOLLECTION = """
                        INSERT INTO romcollections (id,name,parent_id,metadata_id,platform,box_size) 
                        VALUES (?,?,?,?,?,?)
                        """
UPDATE_ROMCOLLECTION = "UPDATE romcollections SET name=?, platform=?, box_size=? WHERE id =?"
UPDATE_ROMCOLLECTION_PARENT = "UPDATE romcollections SET parent_id = ? WHERE id =?"
DELETE_ROMCOLLECTION = "DELETE FROM romcollections WHERE id = ?"

SELECT_ROMCOLLECTION_ASSETS_BY_SET = "SELECT * FROM vw_romcollection_assets WHERE romcollection_id = ?"
SELECT_ROOT_ROMCOLLECTION_ASSETS = "SELECT * FROM vw_romcollection_assets WHERE parent_id IS NULL"
SELECT_ROMCOLLECTIONS_ASSETS_BY_PARENT = "SELECT * FROM vw_romcollection_assets WHERE parent_id = ?"
SELECT_ROMCOLLECTION_ASSETS_BY_ROM = "SELECT ra.* FROM vw_romcollection_assets AS ra INNER JOIN roms_in_romcollection AS rr ON rr.romcollection_id = ra.romcollection_id WHERE rr.rom_id = ?"
SELECT_ROMCOLLECTION_ASSETS_BY_SOURCE = """
    SELECT ra.* FROM vw_romcollection_assets AS ra
    WHERE ra.romcollection_id IN (
        SELECT DISTINCT(rr.romcollection_id) FROM roms_in_romcollection AS rr
        INNER JOIN roms AS r ON rr.rom_id = r.id
        WHERE r.scanned_by_id = ?
    )
"""

SELECT_ROMCOLLECTION_ASSETS = "SELECT * FROM vw_romcollection_assets"
SELECT_ROMCOLLECTION_ASSET_MAPPINGS = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am 
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id 
    INNER JOIN romcollections AS rc ON mm.metadata_id = rc.metadata_id
    """
SELECT_ROOT_ROMCOLLECTION_ASSET_MAPPINGS = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN romcollections AS rc ON mm.metadata_id = rc.metadata_id
    WHERE parent_id IS NULL
    """
SELECT_ROMCOLLECTION_ASSET_MAPPINGS_BY_PARENT = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am 
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN romcollections AS rc ON mm.metadata_id = rc.metadata_id
    WHERE parent_id = ?
    """
SELECT_ROMCOLLECTION_ASSET_MAPPINGS_BY_ROM = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN romcollections AS rc ON mm.metadata_id = rc.metadata_id
    INNER JOIN roms_in_romcollection AS rr ON rr.romcollection_id = rc.id WHERE rr.rom_id = ?
    """
SELECT_ROMCOLLECTION_ASSET_MAPPINGS_BY_SOURCE = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN romcollections AS rc ON mm.metadata_id = rc.metadata_id
    WHERE rc.id IN (
        SELECT DISTINCT(rr.romcollection_id) FROM roms_in_romcollection AS rr
        INNER JOIN roms AS r ON rr.rom_id = r.id
        WHERE r.scanned_by_id = ?
    )
"""
SELECT_SPECIFIC_ROMCOLLECTION_ROM_ASSET_MAPPINGS = """
    SELECT am.*, rm.romcollection_id FROM assetmappings AS am 
    INNER JOIN romcollection_roms_assetmappings AS rm ON rm.assetmapping_id = am.id
    AND rm.romcollection_id = ?
    """
SELECT_ROMCOLLECTION_ROM_ASSET_MAPPINGS = """
    SELECT am.*, rm.romcollection_id FROM assetmappings AS am 
    INNER JOIN romcollection_roms_assetmappings AS rm ON rm.assetmapping_id = am.id
    INNER JOIN romcollections AS rc ON rm.romcollection_id = rc.id
    """
SELECT_ROOT_ROMCOLLECTION_ROM_ASSET_MAPPINGS = """
    SELECT am.*, rm.romcollection_id FROM assetmappings AS am
    INNER JOIN romcollection_roms_assetmappings AS rm ON rm.assetmapping_id = am.id
    INNER JOIN romcollections AS rc ON rm.romcollection_id = rc.id
    WHERE parent_id IS NULL
    """
SELECT_ROMCOLLECTION_ROM_ASSET_MAPPINGS_BY_PARENT = """
    SELECT am.*, rm.romcollection_id FROM assetmappings AS am
    INNER JOIN romcollection_roms_assetmappings AS rm ON rm.assetmapping_id = am.id
    INNER JOIN romcollections AS rc ON rm.romcollection_id = rc.id
    WHERE parent_id = ?
    """
SELECT_ROMCOLLECTION_ROM_ASSET_MAPPINGS_BY_ROM = """
    SELECT am.*, rm.romcollection_id FROM assetmappings AS am
    INNER JOIN romcollection_roms_assetmappings AS rm ON rm.assetmapping_id = am.id 
    INNER JOIN romcollections AS rc ON rm.romcollection_id = rc.id
    INNER JOIN roms_in_romcollection AS rr ON rr.romcollection_id = rc.id WHERE rr.rom_id = ?
    """
SELECT_ROMCOLLECTION_ROM_ASSET_MAPPINGS_BY_SOURCE = """
    SELECT am.*, rm.romcollection_id FROM assetmappings AS am
    INNER JOIN romcollection_roms_assetmappings AS rm ON rm.assetmapping_id = am.id
    INNER JOIN romcollections AS rc ON rm.romcollection_id = rc.id
    WHERE rc.id IN (
        SELECT DISTINCT(rr.romcollection_id) FROM roms_in_romcollection AS rr
        INNER JOIN roms AS r ON rr.rom_id = r.id
        WHERE r.scanned_by_id = ?
    )
"""

INSERT_ROMCOLLECTION_ASSET = "INSERT INTO romcollection_assets (romcollection_id, asset_id) VALUES (?, ?)"
INSERT_ROMCOLLECTION_ROM_ASSET_MAPPING = "INSERT INTO romcollection_roms_assetmappings (romcollection_id, assetmapping_id) VALUES (?,?)"

INSERT_ROM_IN_ROMCOLLECTION = "INSERT INTO roms_in_romcollection (rom_id, romcollection_id) VALUES (?,?)"
REMOVE_ROM_FROM_ROMCOLLECTION = "DELETE FROM roms_in_romcollection WHERE rom_id = ? AND romcollection_id = ?"
REMOVE_ROMS_FROM_ROMCOLLECTION = "DELETE FROM roms_in_romcollection WHERE romcollection_id = ?"

SELECT_ROMCOLLECTION_LAUNCHERS_BY_ROM = """
    SELECT rl.* FROM vw_romcollection_launchers AS rl
    INNER JOIN roms_in_romcollection AS rr ON rr.romcollection_id = rl.romcollection_id
    WHERE rr.rom_id = ?
    """
SELECT_ROMCOLLECTION_LAUNCHERS_BY_SOURCE = """
    SELECT rl.* 
    FROM vw_romcollection_launchers AS rl
    WHERE rl.romcollection_id IN (
        SELECT DISTINCT(rr.romcollection_id) FROM roms_in_romcollection AS rr
        INNER JOIN roms AS r ON rr.rom_id = r.id
        WHERE r.scanned_by_id = ?
    )
    """

SELECT_IMPORT_RULESETS_BY_COLLECTION = """
    SELECT rs.*, s.name AS source_name 
    FROM collection_source_ruleset AS rs
    INNER JOIN sources AS s
        ON rs.source_id = s.id
    WHERE rs.collection_id = ?
    UNION ALL
    SELECT rs.*, NULL AS source_name FROM collection_source_ruleset AS rs
    WHERE rs.source_id IS NULL
    AND rs.collection_id = ?
    """
SELECT_IMPORT_RULESET = """
    SELECT rs.*, s.name AS source_name
    FROM collection_source_ruleset AS rs
    INNER JOIN sources AS s
        ON s.id = rs.source_id
    WHERE rs.ruleset_id = ?
    UNION ALL
    SELECT rs.*, NULL AS source_name
    FROM collection_source_ruleset AS rs
    WHERE rs.ruleset_id = ?
        AND rs.source_id IS NULL
    """
SELECT_IMPORT_RULES_BY_COLLECTION = """
    SELECT r.*
    FROM import_rule AS r
    INNER JOIN collection_source_ruleset AS rs
        ON r.ruleset_id = rs.ruleset_id
    WHERE rs.collection_id = ?
    """
SELECT_IMPORT_RULES_BY_RULESET = "SELECT r.* FROM import_rule AS r WHERE r.ruleset_id = ?"
INSERT_RULESET_FOR_ROMCOLLECTION = """
    INSERT INTO collection_source_ruleset (ruleset_id, source_id, collection_id, set_operator) VALUES (?,?,?,?)
    """
UPDATE_RULESET_FOR_ROMCOLLECTION = """
    UPDATE collection_source_ruleset SET source_id=?, collection_id=?, set_operator=? WHERE ruleset_id=?
    """
DELETE_RULESET = "DELETE FROM collection_source_ruleset WHERE ruleset_id = ?"
INSERT_RULE = "INSERT INTO import_rule (rule_id,ruleset_id,property,value,operator) VALUES (?,?,?,?,?)"
UPDATE_RULE = "UPDATE import_rule SET property=?, value=?, operator=? WHERE rule_id=?"
DELETE_RULE_FROM_RULESET = "DELETE FROM import_rule WHERE rule_id = ? AND ruleset_id = ?"
DELETE_ALL_RULES_FROM_RULESET = "DELETE FROM import_rule WHERE ruleset_id = ?"

#
# ROMsRepository -> ROMs from SQLite DB
#
SELECT_ROM = "SELECT * FROM vw_roms WHERE id = ?"
SELECT_ALL_ROM_IDS = "SELECT id FROM vw_roms"
SELECT_ROM_ASSETS = "SELECT * FROM vw_rom_assets WHERE rom_id = ?"
SELECT_ROM_ASSETPATHS = "SELECT * FROM vw_rom_asset_paths WHERE rom_id = ?"
SELECT_ROM_TAGS = "SELECT * FROM vw_rom_tags WHERE rom_id = ?"
SELECT_ROM_ASSET_MAPPINGS = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN roms AS r ON mm.metadata_id = r.metadata_id
    AND r.id = ?
    """
SELECT_ROMS_BY_SET = """
    SELECT r.* FROM vw_roms AS r
    INNER JOIN roms_in_romcollection AS rs
    ON rs.rom_id = r.id AND rs.romcollection_id = ?
    """
SELECT_ROM_ASSETS_BY_SET = """
    SELECT ra.* FROM vw_rom_assets AS ra
    INNER JOIN roms_in_romcollection AS rs
    ON rs.rom_id = ra.rom_id AND rs.romcollection_id = ?
    """
SELECT_ROM_ASSETPATHS_BY_SET = """
    SELECT rap.* FROM vw_rom_asset_paths AS rap
    INNER JOIN roms_in_romcollection AS rs
    ON rs.rom_id = rap.rom_id AND rs.romcollection_id = ?
    """
SELECT_ROM_TAGS_BY_SET = "SELECT rt.* FROM vw_rom_tags AS rt INNER JOIN roms_in_romcollection AS rs ON rs.rom_id = rt.rom_id AND rs.romcollection_id = ?"
SELECT_ROM_ASSET_MAPPINGS_BY_SET = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am 
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN roms AS r ON mm.metadata_id = r.metadata_id
    INNER JOIN roms_in_romcollection AS rs ON rs.rom_id = r.id
    AND rs.romcollection_id = ?
"""

SELECT_ROMS_BY_CATEGORY = """
    SELECT r.* FROM vw_roms AS r
    INNER JOIN roms_in_category AS rc
    ON rc.rom_id = r.id AND rc.category_id = ?
"""
SELECT_ROM_ASSETS_BY_CATEGORY = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN roms_in_category AS rc ON rc.rom_id = ra.rom_id AND rc.category_id = ?"
SELECT_ROM_ASSETPATHS_BY_CATEGORY = "SELECT rap.* FROM vw_rom_asset_paths AS rap INNER JOIN roms_in_category AS rc ON rc.rom_id = rap.rom_id AND rc.category_id = ?"
SELECT_ROM_TAGS_BY_CATEGORY = "SELECT rt.* FROM vw_rom_tags AS rt INNER JOIN roms_in_category AS rc ON rc.rom_id = rt.rom_id AND rc.category_id = ?"
SELECT_ROM_ASSET_MAPPINGS_BY_CATEGORY = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN roms AS r ON mm.metadata_id = r.metadata_id
    INNER JOIN roms_in_category AS rc ON rc.rom_id = r.id
    AND rc.category_id = ?
"""

SELECT_ROMS_BY_SOURCE = "SELECT r.* FROM vw_roms AS r WHERE r.scanned_by_id = ?"
SELECT_ROM_ASSETS_BY_SOURCE = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN roms AS r ON r.id = ra.rom_id AND r.scanned_by_id = ?"
SELECT_ROM_ASSETPATHS_BY_SOURCE = """
    SELECT rap.* FROM vw_rom_asset_paths AS rap INNER JOIN roms AS r ON r.id = rap.rom_id AND r.scanned_by_id = ?
"""
SELECT_ROM_TAGS_BY_SOURCE = "SELECT rt.* FROM vw_rom_tags AS rt INNER JOIN roms AS r ON r.id = rt.rom_id AND r.scanned_by_id = ?"
SELECT_ROM_ASSET_MAPPINGS_BY_SOURCE = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN roms AS r ON mm.metadata_id = r.metadata_id
        AND r.scanned_by_id = ?
"""
                                    
SELECT_STANDALONE_ROMS = "SELECT r.* FROM vw_roms AS r WHERE r.scanned_by_id IS NULL AND NOT EXISTS (SELECT 1 FROM scanned_roms_data AS detached WHERE detached.rom_id = r.id AND detached.data_key = 'source_detached' AND detached.data_value = '1')"
SELECT_STANDALONE_ROM_ASSETS = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN roms AS r ON r.id = ra.rom_id AND r.scanned_by_id IS NULL AND NOT EXISTS (SELECT 1 FROM scanned_roms_data AS detached WHERE detached.rom_id = r.id AND detached.data_key = 'source_detached' AND detached.data_value = '1')"
SELECT_STANDALONE_ROM_ASSETPATHS = "\n    SELECT rap.* FROM vw_rom_asset_paths AS rap INNER JOIN roms AS r ON r.id = rap.rom_id AND r.scanned_by_id IS NULL AND NOT EXISTS (SELECT 1 FROM scanned_roms_data AS detached WHERE detached.rom_id = r.id AND detached.data_key = 'source_detached' AND detached.data_value = '1')\n"
SELECT_STANDALONE_ROM_TAGS = "SELECT rt.* FROM vw_rom_tags AS rt INNER JOIN roms AS r ON r.id = rt.rom_id AND r.scanned_by_id IS NULL AND NOT EXISTS (SELECT 1 FROM scanned_roms_data AS detached WHERE detached.rom_id = r.id AND detached.data_key = 'source_detached' AND detached.data_value = '1')"
SELECT_STANDALONE_ROM_ASSET_MAPPINGS = "\n    SELECT am.*, mm.metadata_id FROM assetmappings AS am\n    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id\n    INNER JOIN roms AS r ON mm.metadata_id = r.metadata_id\n        AND r.scanned_by_id IS NULL AND NOT EXISTS (SELECT 1 FROM scanned_roms_data AS detached WHERE detached.rom_id = r.id AND detached.data_key = 'source_detached' AND detached.data_value = '1')\n"
                                    
SELECT_ROMS_BY_ROOT_CATEGORY = """
    SELECT r.* FROM vw_roms AS r
    INNER JOIN roms_in_category AS rc ON rc.rom_id = r.id AND rc.category_id IS NULL
    """
SELECT_ROM_ASSETS_BY_ROOT_CATEGORY = """
    SELECT ra.* FROM vw_rom_assets AS ra
    INNER JOIN roms_in_category AS rc ON rc.rom_id = ra.rom_id AND rc.category_id IS NULL
    """
SELECT_ROM_ASSETPATHS_BY_ROOT_CATEGORY = """
    SELECT rap.* FROM vw_rom_asset_paths AS rap
    INNER JOIN roms_in_category AS rc ON rc.rom_id = rap.rom_id AND rc.category_id IS NULL
    """
SELECT_ROM_TAGS_BY_ROOT_CATEGORY = """
    SELECT rt.* FROM vw_rom_tags AS rt INNER JOIN roms_in_category AS rc ON rc.rom_id = rt.rom_id AND rc.category_id IS NULL
    """
SELECT_ROM_ASSET_MAPPINGS_BY_ROOT_CATEGORY = """
    SELECT am.*, mm.metadata_id FROM assetmappings AS am
    INNER JOIN metadata_assetmappings AS mm ON mm.assetmapping_id = am.id
    INNER JOIN roms AS r ON mm.metadata_id = r.metadata_id
    INNER JOIN roms_in_category AS rc ON rc.rom_id = r.id
    AND rc.category_id IS NULL
    """

# Filter values
SELECT_GENRES_BY_COLLECTION = """
    SELECT DISTINCT(r.m_genre) AS genre FROM vw_roms AS r
    INNER JOIN roms_in_romcollection AS rs ON rs.rom_id = r.id AND rs.romcollection_id = ?
    ORDER BY genre
    """
SELECT_YEARS_BY_COLLECTION = """
    SELECT DISTINCT(r.m_year) AS year FROM vw_roms AS r
    INNER JOIN roms_in_romcollection AS rs ON rs.rom_id = r.id AND rs.romcollection_id = ?
    ORDER BY year
    """
SELECT_DEVELOPER_BY_COLLECTION = """
    SELECT DISTINCT(r.m_developer) AS developer FROM vw_roms AS r
    INNER JOIN roms_in_romcollection AS rs ON rs.rom_id = r.id AND rs.romcollection_id = ?
    ORDER BY developer
    """
SELECT_RATING_BY_COLLECTION = """
    SELECT DISTINCT(r.m_rating) AS rating FROM vw_roms AS r
    INNER JOIN roms_in_romcollection AS rs ON rs.rom_id = r.id AND rs.romcollection_id = ?
    ORDER BY rating
    """

INSERT_ROM = """
    INSERT INTO roms (
        id, metadata_id, name, num_of_players, num_of_players_online, esrb_rating, pegi_rating,
        platform, box_size, nointro_status, cloneof, rom_status, scanned_by_id)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
    """

SELECT_MY_FAVOURITES = "SELECT * FROM vw_roms WHERE is_favourite = 1"

# ROMs preserved after source deletion without a valid collection
SELECT_UNASSIGNED_ROMS = "SELECT r.* FROM vw_roms AS r WHERE \n    r.scanned_by_id IS NULL\n    AND EXISTS (\n        SELECT 1\n        FROM scanned_roms_data AS detached\n        WHERE detached.rom_id = r.id\n          AND detached.data_key = 'source_detached'\n          AND detached.data_value = '1'\n    )\n    AND NOT EXISTS (\n        SELECT 1\n        FROM roms_in_romcollection AS membership\n        INNER JOIN romcollections AS collection\n            ON collection.id = membership.romcollection_id\n        WHERE membership.rom_id = r.id\n    )\n ORDER BY r.m_name"
SELECT_UNASSIGNED_ROM_ASSETPATHS = """
    SELECT rap.*
    FROM vw_rom_asset_paths AS rap
    INNER JOIN roms AS r ON r.id = rap.rom_id
    WHERE r.scanned_by_id IS NULL
      AND EXISTS (
          SELECT 1
          FROM scanned_roms_data AS detached
          WHERE detached.rom_id = r.id
            AND detached.data_key = 'source_detached'
            AND detached.data_value = '1'
      )
      AND NOT EXISTS (
          SELECT 1
          FROM roms_in_romcollection AS membership
          INNER JOIN romcollections AS collection
              ON collection.id = membership.romcollection_id
          WHERE membership.rom_id = r.id
      )
"""

SELECT_UNASSIGNED_ROM_ASSETS = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN roms AS r ON r.id = ra.rom_id WHERE \n    r.scanned_by_id IS NULL\n    AND EXISTS (\n        SELECT 1\n        FROM scanned_roms_data AS detached\n        WHERE detached.rom_id = r.id\n          AND detached.data_key = 'source_detached'\n          AND detached.data_value = '1'\n    )\n    AND NOT EXISTS (\n        SELECT 1\n        FROM roms_in_romcollection AS membership\n        INNER JOIN romcollections AS collection\n            ON collection.id = membership.romcollection_id\n        WHERE membership.rom_id = r.id\n    )\n"

SELECT_RECENTLY_PLAYED_ROMS = """
    SELECT * FROM vw_roms
    WHERE last_launch_timestamp IS NOT NULL
    ORDER BY last_launch_timestamp DESC LIMIT 100
    """
SELECT_MOST_PLAYED_ROMS = """
    SELECT * FROM vw_roms
    WHERE launch_count > 0
    ORDER BY launch_count DESC LIMIT 100
    """
SELECT_FAVOURITES_ROM_ASSETS = """
    SELECT ra.* FROM vw_rom_assets AS ra
    INNER JOIN roms AS r ON r.id = ra.rom_id
    WHERE r.is_favourite = 1
    """
SELECT_RECENTLY_PLAYED_ROM_ASSETS = """
    SELECT ra.* FROM vw_rom_assets AS ra
    INNER JOIN (
        SELECT id FROM roms
        WHERE last_launch_timestamp IS NOT NULL
        ORDER BY last_launch_timestamp DESC LIMIT 100
    ) AS recent ON recent.id = ra.rom_id
    """
SELECT_MOST_PLAYED_ROM_ASSETS = """
    SELECT ra.* FROM vw_rom_assets AS ra
    INNER JOIN (
        SELECT id FROM roms
        WHERE launch_count > 0
        ORDER BY launch_count DESC LIMIT 100
    ) AS most_played ON most_played.id = ra.rom_id
    """

SELECT_BY_TITLE = "SELECT * FROM vw_roms WHERE m_name LIKE ? || '%'"
SELECT_BY_GENRE = "SELECT * FROM vw_roms WHERE m_genre = ?"
SELECT_BY_DEVELOPER = "SELECT * FROM vw_roms WHERE m_developer = ?"
SELECT_BY_YEAR = "SELECT * FROM vw_roms WHERE m_year = ?"
SELECT_BY_NPLAYERS = "SELECT * FROM vw_roms WHERE nplayers = ?"
SELECT_BY_ESRB = "SELECT * FROM vw_roms WHERE esrb = ?"
SELECT_BY_PEGI = "SELECT * FROM vw_roms WHERE pegi = ?"
SELECT_BY_RATING = "SELECT * FROM vw_roms WHERE m_rating = ?"
                                
SELECT_BY_TITLE_ASSETS = """
    SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN vw_roms AS r
    ON r.id = ra.rom_id WHERE UPPER(r.m_name) LIKE ? || '%'
    """
SELECT_BY_GENRE_ASSETS = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN vw_roms AS r ON r.id = ra.rom_id WHERE r.m_genre = ?"
SELECT_BY_DEVELOPER_ASSETS = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN vw_roms AS r ON r.id = ra.rom_id WHERE r.m_developer = ?"
SELECT_BY_YEAR_ASSETS = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN vw_roms AS r ON r.id = ra.rom_id WHERE r.m_year = ?"
SELECT_BY_NPLAYERS_ASSETS = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN vw_roms AS r ON r.id = ra.rom_id WHERE r.nplayers = ?"
SELECT_BY_ESRB_ASSETS = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN vw_roms AS r ON r.id = ra.rom_id WHERE r.esrb = ?"
SELECT_BY_PEGI_ASSETS = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN vw_roms AS r ON r.id = ra.rom_id WHERE r.pegi = ?"
SELECT_BY_RATING_ASSETS = "SELECT ra.* FROM vw_rom_assets AS ra INNER JOIN vw_roms AS r ON r.id = ra.rom_id WHERE r.m_rating = ?"
                                
INSERT_ROM_ASSET = "INSERT INTO rom_assets (rom_id, asset_id) VALUES (?, ?)"
INSERT_ROM_ASSET_PATH = "INSERT INTO rom_assetpaths (rom_id, assetpaths_id) VALUES (?, ?)"
INSERT_ROM_SCANNED_DATA = "INSERT INTO scanned_roms_data (rom_id, data_key, data_value) VALUES (?, ?, ?)"

UPDATE_ROM = """
    UPDATE roms
    SET name=?, num_of_players=?, num_of_players_online=?, esrb_rating=?, pegi_rating=?, platform=?, box_size=?,
    nointro_status=?, cloneof=?, rom_status=?, launch_count=?, last_launch_timestamp=?,
    is_favourite=?, scanned_by_id=?, updated_on=CURRENT_TIMESTAMP WHERE id =?
    """
DELETE_ROM = "DELETE FROM roms WHERE id = ?"
DELETE_ROMS_BY_COLLECTION = "DELETE FROM roms WHERE id IN (SELECT rc.rom_id FROM roms_in_romcollection AS rc WHERE rc.romcollection_id = ?)"

SELECT_ROM_SCANNED_DATA = "SELECT s.* FROM scanned_roms_data AS s WHERE s.rom_id = ?"
SELECT_ROM_SCANNED_DATA_BY_SET = """
    SELECT s.* FROM scanned_roms_data AS s INNER JOIN roms_in_romcollection AS rs
    ON rs.rom_id = s.rom_id AND rs.romcollection_id = ?
    """
SELECT_ROM_SCANNED_DATA_BY_CATEGORY = """
    SELECT s.* FROM scanned_roms_data AS s INNER JOIN roms_in_category AS rc
    ON rc.rom_id = s.rom_id AND rc.category_id = ?
    """
SELECT_ROM_SCANNED_DATA_BY_SOURCE = """
    SELECT s.* FROM scanned_roms_data AS s INNER JOIN roms AS r ON r.id = s.rom_id AND r.scanned_by_id = ?
    """
SELECT_ROM_SCANNED_DATA_BY_ROOT_CATEGORY = """
    SELECT s.* FROM scanned_roms_data AS s INNER JOIN roms_in_category AS rc
    ON rc.rom_id = s.rom_id AND rc.category_id IS NULL
    """
SELECT_STANDALONE_ROM_SCANNED_DATA = "\n    SELECT s.* FROM scanned_roms_data AS s INNER JOIN roms AS r ON r.id = s.rom_id AND r.scanned_by_id IS NULL AND NOT EXISTS (SELECT 1 FROM scanned_roms_data AS detached WHERE detached.rom_id = r.id AND detached.data_key = 'source_detached' AND detached.data_value = '1')\n"
DELETE_SCANNED_DATA = "DELETE FROM scanned_roms_data WHERE rom_id = ?"

SELECT_TAGS = "SELECT * FROM tags"
INSERT_TAG = "INSERT INTO tags (id, tag) VALUES (?,?)"
ADD_TAG_TO_ROM = "INSERT INTO metatags (metadata_id, tag_id) VALUES (?,?)"
DELETE_EXISTING_ROM_TAGS = "DELETE FROM metatags WHERE metadata_id = ?"
DELETE_TAG = "DELETE FROM tags WHERE id = ?"

#
# AklAddonRepository -> AKL Adoon objects from SQLite DB
#
SELECT_ADDON = "SELECT * FROM akl_addon WHERE id = ?"
SELECT_ADDON_BY_ADDON_ID = "SELECT * FROM akl_addon WHERE addon_id = ? AND addon_type = ?"
SELECT_ADDONS = "SELECT * FROM akl_addon"
SELECT_LAUNCHER_ADDONS = "SELECT * FROM akl_addon WHERE addon_type = 'LAUNCHER' ORDER BY name"
SELECT_SCANNER_ADDONS = "SELECT * FROM akl_addon WHERE addon_type = 'SCANNER' ORDER BY name"
SELECT_SCRAPER_ADDONS = "SELECT * FROM akl_addon WHERE addon_type = 'SCRAPER' ORDER BY name"
INSERT_ADDON = "INSERT INTO akl_addon(id, name, addon_id, version, addon_type, extra_settings) VALUES(?,?,?,?,?,?)"
UPDATE_ADDON = """
    UPDATE akl_addon SET name = ?, addon_id = ?, version = ?, addon_type = ?, extra_settings = ? WHERE id = ?
    """

# Source
SELECT_SOURCE = "SELECT * FROM vw_sources WHERE id = ?"
SELECT_SOURCES = "SELECT * FROM vw_sources"
SELECT_ROMCOLLECTION_IDS_BY_SOURCE = "SELECT collection_id FROM collection_source_ruleset WHERE source_id = ?"
SELECT_SOURCES_BY_ROMCOLLECTION = """
    SELECT s.* FROM vw_sources AS s WHERE s.id IN (
        SELECT DISTINCT(r.scanned_by_id)
        FROM roms AS r
        INNER JOIN roms_in_romcollection AS rrs ON r.id = rrs.rom_id AND rrs.romcollection_id = ?)
    """
    
SELECT_SOURCE_ASSET_PATHS = "SELECT * FROM vw_source_asset_paths WHERE source_id = ?"

INSERT_SOURCE = """
                INSERT INTO sources (id,name,platform,box_size,assets_path,last_scan_timestamp,settings,akl_addon_id)
                VALUES (?,?,?,?,?,?,?,?)
                """
UPDATE_SOURCE = "UPDATE sources SET name=?, platform=?, box_size=?, assets_path=?, last_scan_timestamp=?, settings=? WHERE id =?"
DELETE_SOURCE = "DELETE FROM sources WHERE id = ?"

INSERT_SOURCE_ASSET_PATH = "INSERT INTO source_assetpaths (source_id, assetpaths_id) VALUES (?, ?)"
REMOVE_ROMS_FROM_SOURCE = "DELETE FROM roms WHERE scanned_by_id = ?"

# Launchers
SELECT_SOURCE_LAUNCHERS = "SELECT * FROM vw_source_launchers WHERE source_id = ?"
INSERT_SOURCE_LAUNCHER = "INSERT INTO source_launchers (launcher_id, source_id, is_default) VALUES (?,?,?)"
UPDATE_SOURCE_LAUNCHER = "UPDATE source_launchers SET is_default = ? WHERE source_id = ? AND launcher_id = ?"
DELETE_SOURCE_LAUNCHERS = "DELETE FROM source_launchers WHERE source_id = ?"
DELETE_SOURCE_LAUNCHER = "DELETE FROM source_launchers WHERE source_id = ? AND launcher_id = ?"

SELECT_ROM_LAUNCHERS = "SELECT * FROM vw_rom_launchers WHERE rom_id = ?"
INSERT_ROM_LAUNCHER = "INSERT INTO rom_launchers (launcher_id, rom_id, is_default) VALUES (?,?,?)"
UPDATE_ROM_LAUNCHER = "UPDATE rom_launchers SET is_default = ? WHERE rom_id = ? AND launcher_id = ?"
DELETE_ROM_LAUNCHERS = "DELETE FROM rom_launchers WHERE rom_id = ?"
DELETE_ROM_LAUNCHER = "DELETE FROM rom_launchers WHERE rom_id = ? AND launcher_id = ?"

SELECT_ROMCOLLECTION_LAUNCHERS = "SELECT * FROM vw_romcollection_launchers WHERE romcollection_id = ?"
INSERT_ROMCOLLECTION_LAUNCHER = "INSERT INTO romcollection_launchers (launcher_id, romcollection_id, is_default) VALUES (?,?,?)"
UPDATE_ROMCOLLECTION_LAUNCHER = "UPDATE romcollection_launchers SET is_default = ? WHERE romcollection_id = ? AND launcher_id = ?"
DELETE_ROMCOLLECTION_LAUNCHERS = "DELETE FROM romcollection_launchers WHERE romcollection_id = ?"
DELETE_ROMCOLLECTION_LAUNCHER = "DELETE FROM romcollection_launchers WHERE romcollection_id = ? AND launcher_id = ?"

SELECT_LAUNCHER = """
    SELECT l.*,
        a.id AS associated_addon_id,
        a.name as addon_name,
        a.addon_id,
        a.version,
        a.addon_type,
        a.extra_settings
    FROM launchers AS l INNER JOIN akl_addon AS a on l.akl_addon_id = a.id
    WHERE l.id = ?
"""
SELECT_LAUNCHERS = """
    SELECT l.*,
        a.id AS associated_addon_id,
        a.name AS addon_name,
        a.addon_id,
        a.version,
        a.addon_type,
        a.extra_settings
    FROM launchers AS l INNER JOIN akl_addon AS a on l.akl_addon_id = a.id
"""
INSERT_LAUNCHER = "INSERT INTO launchers (id, name, akl_addon_id, settings) VALUES (?,?,?,?)"
UPDATE_LAUNCHER = "UPDATE launchers SET name = ?, settings = ? WHERE id = ?"
DELETE_LAUNCHER = "DELETE FROM launchers WHERE id = ?"


# Restricted bulk scraper persistence.
# These queries intentionally exclude operational ROM state,
# scanner data, launchers, asset mappings and user preferences.

UPDATE_SCRAPED_ROM_METADATA = """
    UPDATE metadata
    SET year=?, genre=?, developer=?, rating=?, plot=?
    WHERE id=?
    """

UPDATE_SCRAPED_ROM_FIELDS = """
    UPDATE roms
    SET name=?, num_of_players=?, num_of_players_online=?,
        esrb_rating=?, pegi_rating=?,
        updated_on=CURRENT_TIMESTAMP
    WHERE id=?
    """


# Restricted bulk scraper artwork persistence.
# Existing assets must belong exclusively to the intended ROM.
# Asset types and ownership relationships must remain unchanged.

SELECT_SCRAPED_ROM_ASSET_OWNERSHIP = """
    SELECT assets.id, assets.filepath, assets.asset_type
    FROM assets
    WHERE assets.id = ?
      AND assets.asset_type = ?
      AND EXISTS (
          SELECT 1 FROM rom_assets
          WHERE rom_assets.asset_id = assets.id
            AND rom_assets.rom_id = ?
      )
      AND (
          SELECT COUNT(*) FROM rom_assets
          WHERE rom_assets.asset_id = assets.id
      ) = 1
      AND NOT EXISTS (
          SELECT 1 FROM category_assets
          WHERE category_assets.asset_id = assets.id
      )
      AND NOT EXISTS (
          SELECT 1 FROM romcollection_assets
          WHERE romcollection_assets.asset_id = assets.id
      )
    """

UPDATE_SCRAPED_ROM_ASSET = """
    UPDATE assets
    SET filepath = ?
    WHERE id = ?
      AND asset_type = ?
      AND EXISTS (
          SELECT 1 FROM rom_assets
          WHERE rom_assets.asset_id = assets.id
            AND rom_assets.rom_id = ?
      )
      AND (
          SELECT COUNT(*) FROM rom_assets
          WHERE rom_assets.asset_id = assets.id
      ) = 1
      AND NOT EXISTS (
          SELECT 1 FROM category_assets
          WHERE category_assets.asset_id = assets.id
      )
      AND NOT EXISTS (
          SELECT 1 FROM romcollection_assets
          WHERE romcollection_assets.asset_id = assets.id
      )
    """


# Restricted bulk scraper additive tag persistence.
# Never delete or replace existing tag associations.

SELECT_SCRAPED_ROM_METADATA_OWNERSHIP = """
    SELECT metadata.id AS metadata_id
    FROM metadata
    INNER JOIN roms ON roms.metadata_id = metadata.id
    WHERE metadata.id = ?
      AND roms.id = ?
      AND (
          SELECT COUNT(*) FROM roms AS owners
          WHERE owners.metadata_id = metadata.id
      ) = 1
      AND NOT EXISTS (
          SELECT 1 FROM categories
          WHERE categories.metadata_id = metadata.id
      )
      AND NOT EXISTS (
          SELECT 1 FROM romcollections
          WHERE romcollections.metadata_id = metadata.id
      )
    """

ADD_SCRAPED_ROM_TAG = """
    INSERT INTO metatags (metadata_id, tag_id)
    SELECT metadata.id, tags.id
    FROM metadata
    INNER JOIN roms ON roms.metadata_id = metadata.id
    CROSS JOIN tags
    WHERE metadata.id = ?
      AND roms.id = ?
      AND tags.id = ?
      AND (
          SELECT COUNT(*) FROM roms AS owners
          WHERE owners.metadata_id = metadata.id
      ) = 1
      AND NOT EXISTS (
          SELECT 1 FROM categories
          WHERE categories.metadata_id = metadata.id
      )
      AND NOT EXISTS (
          SELECT 1 FROM romcollections
          WHERE romcollections.metadata_id = metadata.id
      )
      AND NOT EXISTS (
          SELECT 1 FROM metatags AS existing
          WHERE existing.metadata_id = metadata.id
            AND existing.tag_id = tags.id
      )
    """


# Retrieve every artwork association for a ROM and asset type.
# Do not collapse duplicate records or duplicate associations.

SELECT_SCRAPED_ROM_ASSETS_BY_TYPE = """
    SELECT assets.id, assets.filepath, assets.asset_type,
           rom_assets.rom_id
    FROM rom_assets
    INNER JOIN assets ON assets.id = rom_assets.asset_id
    INNER JOIN roms ON roms.id = rom_assets.rom_id
    WHERE rom_assets.rom_id = ?
      AND assets.asset_type = ?
    ORDER BY assets.id
    """


SELECT_SCAN_SOURCES_BY_ROMCOLLECTION = """
    SELECT s.*
    FROM vw_sources AS s
    WHERE EXISTS (
        SELECT 1
        FROM collection_source_ruleset AS csr
        WHERE csr.collection_id = ?
        AND (
            csr.source_id = s.id
            OR csr.source_id IS NULL
        )
    )
    ORDER BY s.name, s.id
"""


SELECT_ROM_FAVOURITE_STATUS = """
SELECT is_favourite FROM roms WHERE id = ?
"""

UPDATE_ROM_FAVOURITE_STATUS = """
UPDATE roms
SET is_favourite = ?, updated_on = CURRENT_TIMESTAMP
WHERE id = ?
"""
