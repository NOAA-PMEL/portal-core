var dagcomponentfuncs = window.dashAgGridComponentFunctions = window.dashAgGridComponentFunctions || {};

// ===================================================================
// 1. EDIT DROPDOWN BUTTON (Dynamic Collision Detection)
// ===================================================================
dagcomponentfuncs.EditDropdownButton = function (props) {
    const [open, setOpen] = React.useState(false);
    const [menuPos, setMenuPos] = React.useState(null);
    const [hoveredIdx, setHoveredIdx] = React.useState(null);
    const [, forceUpdate] = React.useReducer(function (x) {
        return x + 1;
    }, 0);
    const wrapperRef = React.useRef(null);
    const buttonRef = React.useRef(null);
    const menuRef = React.useRef(null);

    React.useEffect(function () {
        const node = props.node;
        if (!node || typeof node.addEventListener !== 'function') return;
        function onDataChanged() {
            forceUpdate();
        }
        node.addEventListener('dataChanged', onDataChanged);
        return function () {
            if (typeof node.removeEventListener === 'function') {
                node.removeEventListener('dataChanged', onDataChanged);
            }
        };
    }, [props.node]);

    const rowData = (props.node && props.node.data) || props.data || {};
    const generatedFiles = Array.isArray(rowData.generated) ? rowData.generated : [];
    const hasGenerated = generatedFiles.length > 0;

    React.useLayoutEffect(function () {
        if (!open || !buttonRef.current) return;

        function updatePosition() {
            const rect = buttonRef.current.getBoundingClientRect();
            const estimatedHeight = 185;
            const spaceBelow = window.innerHeight - rect.bottom;
            const dropUp = spaceBelow < estimatedHeight && rect.top > estimatedHeight;
            const right = Math.max(8, window.innerWidth - rect.right);

            setMenuPos(
                dropUp
                    ? { bottom: window.innerHeight - rect.top + 5, top: 'auto', right: right }
                    : { top: rect.bottom + 5, bottom: 'auto', right: right }
            );
        }

        updatePosition();
        window.addEventListener('resize', updatePosition);
        return function () { window.removeEventListener('resize', updatePosition); };
    }, [open]);

    React.useEffect(function () {
        if (!open) return;

        function handleClickOutside(e) {
            const inWrapper = wrapperRef.current && wrapperRef.current.contains(e.target);
            const inMenu = menuRef.current && menuRef.current.contains(e.target);
            if (!inWrapper && !inMenu) setOpen(false);
        }
        function handleScroll() { setOpen(false); }
        function handleKeyDown(e) { if (e.key === 'Escape') setOpen(false); }

        document.addEventListener('mousedown', handleClickOutside);
        window.addEventListener('scroll', handleScroll, true);
        document.addEventListener('keydown', handleKeyDown);
        return function () {
            document.removeEventListener('mousedown', handleClickOutside);
            window.removeEventListener('scroll', handleScroll, true);
            document.removeEventListener('keydown', handleKeyDown);
        };
    }, [open]);

    function handleSelect(target) {
        setOpen(false);
        window.dash_clientside.set_props('edit-click-store', {
            data: { db_id: props.node.id, target: target },
        });
    }

    function handleDownloadNetcdf() {
        if (!hasGenerated) return;
        setOpen(false);
        const storeId = document.getElementById('portal-download-nc-store')
            ? 'portal-download-nc-store'
            : 'ocean-sites-download-nc-store';
        window.dash_clientside.set_props(storeId, {
            data: { db_id: props.node.id, ts: Date.now() },
        });
    }

    const menuItems = [
        { target: 'metadata', icon: '✏️', label: 'Metadata' },
        { target: 'step-1', icon: '📄', label: 'Data Files' },
        { target: 'step-2', icon: '📎', label: 'Supplemental Files' },
    ];

    const menuNode = open && menuPos
        ? React.createElement(
              'div',
              {
                  ref: menuRef,
                  style: {
                      position: 'fixed',
                      top: menuPos.top,
                      bottom: menuPos.bottom,
                      right: menuPos.right,
                      background: '#1e1e1e',
                      border: '1px solid #00b4d8',
                      borderRadius: '6px',
                      boxShadow: '0 4px 16px rgba(0, 180, 216, 0.25)',
                      minWidth: '215px',
                      padding: '4px 0',
                      zIndex: 99999,
                      fontFamily: "'JetBrains Mono', 'Fira Code', monospace",
                  },
              },
              menuItems.map(function (item, idx) {
                  const isHovered = hoveredIdx === idx;
                  return React.createElement(
                      'div',
                      {
                          key: item.target,
                          onClick: function () { handleSelect(item.target); },
                          onMouseEnter: function () { setHoveredIdx(idx); },
                          onMouseLeave: function () { setHoveredIdx(null); },
                          style: {
                              display: 'flex',
                              alignItems: 'center',
                              gap: '10px',
                              padding: '8px 14px',
                              fontSize: '12.5px',
                              fontWeight: '600',
                              fontFamily: "'JetBrains Mono', 'Fira Code', monospace",
                              color: '#e6e6e6',
                              cursor: 'pointer',
                              backgroundColor: isHovered ? 'rgba(0, 180, 216, 0.14)' : 'transparent',
                              whiteSpace: 'nowrap',
                          },
                      },
                      React.createElement('span', null, item.icon),
                      React.createElement('span', null, item.label)
                  );
              }),
              React.createElement('div', {
                  style: { height: '1px', backgroundColor: 'rgba(0, 180, 216, 0.25)', margin: '4px 0' },
              }),
              React.createElement(
                  'div',
                  {
                      onClick: handleDownloadNetcdf,
                      onMouseEnter: function () { if (hasGenerated) setHoveredIdx('download-nc'); },
                      onMouseLeave: function () { setHoveredIdx(null); },
                      title: hasGenerated
                          ? 'Download metadata-patched NetCDF (.nc)'
                          : 'Open Metadata and click Save to generate the patched NetCDF first',
                      style: {
                          display: 'flex',
                          alignItems: 'center',
                          gap: '10px',
                          padding: '8px 14px',
                          fontSize: '12.5px',
                          fontWeight: '600',
                          fontFamily: "'JetBrains Mono', 'Fira Code', monospace",
                          color: hasGenerated ? '#38d9a9' : '#666',
                          cursor: hasGenerated ? 'pointer' : 'not-allowed',
                          backgroundColor: hasGenerated && hoveredIdx === 'download-nc'
                              ? 'rgba(56, 217, 169, 0.12)'
                              : 'transparent',
                          whiteSpace: 'nowrap',
                      },
                  },
                  React.createElement('span', null, hasGenerated ? 'Download Edited NetCDF' : 'Edited NetCDF Not Ready')
              )
          )
        : null;

    const hasPortal =
        typeof window.ReactDOM !== 'undefined' &&
        typeof window.ReactDOM.createPortal === 'function';

    return React.createElement(
        'div',
        { ref: wrapperRef, style: { position: 'relative', display: 'inline-block', zIndex: open ? 1000 : 1 } },
        React.createElement(
            'button',
            {
                ref: buttonRef,
                onClick: function () { setOpen(function (o) { return !o; }); },
                style: {
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: '4px',
                    background: 'rgba(255,255,255,0.04)',
                    border: '2px solid #666',
                    borderRadius: '4px',
                    color: '#aaa',
                    cursor: 'pointer',
                    fontSize: '12px',
                    fontWeight: '500',
                    padding: '2px 6px',
                    whiteSpace: 'nowrap',
                },
            },
            'Edit ',
            React.createElement(
                'span',
                {
                    style: {
                        fontSize: '9px',
                        opacity: 0.6,
                        display: 'inline-block',
                        transform: open ? 'rotate(180deg)' : 'rotate(0deg)',
                        transition: 'transform 0.15s',
                    },
                },
                '▾'
            )
        ),
        menuNode && (hasPortal ? window.ReactDOM.createPortal(menuNode, document.body) : menuNode)
    );
};

// ===================================================================
// 2. SUBMIT DROPDOWN BUTTON (Dynamic Collision Detection)
// ===================================================================
dagcomponentfuncs.SubmitDropdownButton = function (props) {
    const [open, setOpen] = React.useState(false);
    const [destinations, setDestinations] = React.useState([]);
    const [dropUp, setDropUp] = React.useState(false); // Track direction dynamically
    const wrapperRef = React.useRef(null);

    // Dynamic position checking on open
    React.useEffect(function () {
        if (!open || !wrapperRef.current) return;

        // Find AG-Grid's internal viewport or default to document.body
        const gridViewport = wrapperRef.current.closest('.ag-body-viewport') || document.body;
        
        const buttonRect = wrapperRef.current.getBoundingClientRect();
        const gridRect = gridViewport.getBoundingClientRect();

        // Available space below the button
        const spaceBelow = gridRect.bottom - buttonRect.bottom;
        
        // Dynamically estimate height based on how many server configurations loaded
        // ~35px height per item + 20px padding buffer
        const estimatedDropdownHeight = (destinations.length * 35) + 20; 

        // If space is tight, flip it up!
        if (spaceBelow < estimatedDropdownHeight) {
            setDropUp(true);
        } else {
            setDropUp(false);
        }
    }, [open, destinations]); // Triggers when menu opens or when destinations finish loading

    // Close dropdown when clicking outside
    React.useEffect(function () {
        function handleClickOutside(e) {
            if (wrapperRef.current && !wrapperRef.current.contains(e.target)) {
                setOpen(false);
            }
        }
        document.addEventListener('mousedown', handleClickOutside);
        return function () { document.removeEventListener('mousedown', handleClickOutside); };
    }, []);

    function handleSelect(destination) {
        setOpen(false);
        window.dash_clientside.set_props("archive-click-store", {
            data: { db_id: props.node.id, destination: destination }
        });
    }

    // Fetch destinations from server config on mount
    React.useEffect(function () {
        fetch('archives-config')
            .then(function (r) { return r.json(); })
            .then(function (data) { setDestinations(data); })
            .catch(function (err) { console.error('Failed to load archive config:', err); });
    }, []);

    return React.createElement(
        'div',
        { ref: wrapperRef, style: { position: 'relative', display: 'inline-block', zIndex: open ? 1000 : 1 } },

        React.createElement(
            'button',
            {
                onClick: function () { setOpen(function (o) { return !o; }); },
                style: {
                    display: 'inline-flex', alignItems: 'center', gap: '4px',
                    background: 'rgba(56,217,169,0.05)', border: '2px solid rgba(56,217,169,0.6)',
                    borderRadius: '4px', color: '#38d9a9', cursor: 'pointer',
                    fontSize: '12px', fontWeight: '500', padding: '2px 6px',
                    whiteSpace: 'nowrap'
                }
            },
            'Submit ',
            React.createElement('span', { style: {
                fontSize: '9px', opacity: 0.6,
                display: 'inline-block',
                transform: open ? 'rotate(180deg)' : 'rotate(0deg)',
                transition: 'transform 0.15s'
            }}, '▾')
        ),

        open && React.createElement(
            'div',
            {
                style: {
                    position: 'absolute', 
                    // Dynamic Positioning based on dropUp state
                    top: dropUp ? 'auto' : 'calc(100% + 5px)', 
                    bottom: dropUp ? 'calc(100% + 5px)' : 'auto',
                    right: 0,
                    background: '#1e1e1e', 
                    border: '2px solid #00d2ff',
                    borderRadius: '6px', 
                    boxShadow: '0 8px 32px rgba(0, 210, 255, 0.25)',
                    minWidth: '240px', 
                    zIndex: 9999, 
                    overflow: 'hidden'
                }
            },

            destinations.map(function (dest) {
                return React.createElement(
                    'button',
                    {
                        key: dest.key,
                        onClick: dest.enabled ? function () { handleSelect(dest.key); } : null,
                        style: {
                            display: 'flex', alignItems: 'center', gap: '10px',
                            background: 'none', border: 'none',
                            color: dest.enabled ? '#aaa' : '#777',
                            cursor: dest.enabled ? 'pointer' : 'default',
                            fontSize: '12px', padding: '9px 14px',
                            textAlign: 'left', width: '100%',
                            opacity: dest.enabled ? 1 : 0.5
                        },
                        onMouseOver: dest.enabled ? function (e) { e.currentTarget.style.background = 'rgba(56,217,169,0.08)'; e.currentTarget.style.color = '#00d2ff'; } : null,
                        onMouseOut:  dest.enabled ? function (e) { e.currentTarget.style.background = 'none'; e.currentTarget.style.color = '#aaa'; } : null,
                    },
                    React.createElement('span', { style: { fontSize: '13px', width: '18px', textAlign: 'center' } }, dest.icon),
                    React.createElement('div', { style: { display: 'flex', flexDirection: 'column' } },
                        React.createElement('span', null, dest.label),
                        React.createElement('span', { style: { fontSize: '10px', color: '#444', marginTop: '1px' } }, dest.sub)
                    )
                );
            })
        )
    );
};

// ===================================================================
// 3. DATA FILE LIST RENDERER
// ===================================================================
dagcomponentfuncs.DataFileListRenderer = function (props) {
    if (!props.value || props.value.length === 0) {
        return React.createElement(
            'span',
            {
                style: {
                    color: '#aaa',
                    fontStyle: 'italic',
                    fontSize: '0.88em',
                    lineHeight: '1.25',
                    whiteSpace: 'normal',
                    display: 'inline-block',
                }
            },
            'No data file'
        );
    }

    var fileItems = props.value.map(function(filename) {
        function onFileClick(e) {
            e.stopPropagation();
            window.dash_clientside.set_props("file-click-store", {
                data: { filename: filename, db_id: props.node.id, colId: props.column.colId, ts: Date.now() }
            });
        }

        return React.createElement('div', {
            onClick: onFileClick,
            style: {
                backgroundColor: '#e3f2fd', border: '1px solid #90caf9', borderRadius: '4px',
                padding: '2px 10px',
                marginBottom: '4px', cursor: 'pointer',
                width: 'fit-content', maxWidth: '100%',
                fontSize: '0.9em', fontWeight: '500', color: '#0d47a1',
                display: 'flex', alignItems: 'center', overflow: 'hidden', minWidth: 0,
                boxSizing: 'border-box'
            },
            title: filename,
            onMouseOver: function(e){ e.currentTarget.style.backgroundColor = '#bbdefb'; },
            onMouseOut:  function(e){ e.currentTarget.style.backgroundColor = '#e3f2fd'; }
        },
            React.createElement('div', {style: { 
                display: 'flex', flexDirection: 'column',
                overflow: 'hidden', minWidth: 0
            }},
                // 1. Filename row
                React.createElement('span', {style: {
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                    minWidth: 0,
                    lineHeight: '1.2'
                }}, filename),
                
                // 2. Sub-row: Chart icon directly adjacent to preview text to save vertical space
                React.createElement('div', {style: { 
                    display: 'flex', 
                    alignItems: 'center', 
                    marginTop: '1px',
                    lineHeight: '1'
                }},
                    React.createElement('span', {style: {fontSize: '1em', marginRight: '4px'}}, '📈'),
                    React.createElement('span', {style: {
                        fontSize: '0.8em',
                        color: '#1565c0',
                        opacity: 0.75,
                        fontWeight: '400',
                    }}, 'Click to preview ➔')
                )
            )
        );
    });

    return React.createElement(
        'div',
        { style: { padding: '4px 0', width: '100%', overflow: 'hidden', minWidth: 0 } },
        fileItems
    );
};

// ===================================================================
// 4. SUPPLEMENTAL FILE LIST RENDERER
// ===================================================================
dagcomponentfuncs.SuppFileListRenderer = function (props) {
    if (!props.value || props.value.length === 0) {
        return React.createElement(
            'span',
            {
                style: {
                    color: '#aaa',
                    fontStyle: 'italic',
                    fontSize: '0.88em',
                    lineHeight: '1.25',
                    whiteSpace: 'normal',
                    display: 'inline-block',
                    maxWidth: '100%',
                }
            },
            'No supplemental files'
        );
    }
    var basePath = window.location.pathname.replace(/\/+$/, '');
    var subId = props.node && props.node.id ? String(props.node.id) : '';

    var fileItems = props.value.map(function(filename) {
        var fileUrl =
            basePath +
            '/supplemental-file/' +
            encodeURIComponent(subId) +
            '/' +
            encodeURIComponent(filename);

        return React.createElement('a', {
            key: filename,
            href: fileUrl,
            target: '_blank',
            rel: 'noopener noreferrer',
            onClick: function(e) { e.stopPropagation(); },
            style: {
                backgroundColor: '#fff3e0', border: '1px solid #ffb74d', borderRadius: '4px',
                padding: '2px 8px', marginBottom: '4px', cursor: 'pointer', width: 'fit-content', maxWidth: '100%',
                minHeight: '36px',
                display: 'flex', alignItems: 'center',
                fontSize: '0.9em', color: '#e65100', textDecoration: 'none',
                overflow: 'hidden', minWidth: 0,
                boxSizing: 'border-box'
            },
            title: 'Open or download ' + filename,
            onMouseOver: function(e){ e.currentTarget.style.backgroundColor = '#ffe0b2'; },
            onMouseOut:  function(e){ e.currentTarget.style.backgroundColor = '#fff3e0'; }
        },
            React.createElement('span', {style: {
                marginRight: '6px',
                fontSize: '1em',
                lineHeight: '1',
                flexShrink: 0
            }}, '📄'),
            React.createElement('span', {style: {
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
                minWidth: 0,
                lineHeight: '1.2'
            }}, filename)
        );
    });
    return React.createElement(
        'div',
        { style: { padding: '4px 0', width: '100%', overflow: 'hidden', minWidth: 0 } },
        fileItems
    );
};

// ===================================================================
// 5. New Badge Renderer when new submissions get added
// ===================================================================
dagcomponentfuncs.SubmissionIdRenderer = function (props) {
    // Look directly at the row data flag
    var isNew = props.data && props.data.is_new;

    return React.createElement(
        'span',
        { style: { display: 'inline-flex', alignItems: 'center', gap: '6px' } },
        React.createElement('span', null, props.value),
        isNew && React.createElement(
            'span',
            {
                style: {
                    display: 'inline-block',
                    background: 'rgba(0,210,255,0.12)',
                    border: '1px solid rgba(0,210,255,0.45)',
                    color: '#00d2ff',
                    fontSize: '10px',
                    fontWeight: '600',
                    padding: '1px 7px',
                    borderRadius: '10px',
                    letterSpacing: '0.04em',
                    lineHeight: '1.6'
                }
            },
            'NEW'
        )
    );
};

// ===================================================================
// 6. VALIDATION SUMMARY RENDERER (Errors + Warnings Badges)
// ===================================================================
// ===================================================================
// 5. VALIDATION SUMMARY RENDERER (Errors + Warnings Badges)
// ===================================================================
(function ensureValidationContainerStyle() {
    if (typeof document === 'undefined' || document.getElementById('portal-val-container-css')) {
        return;
    }
    var style = document.createElement('style');
    style.id = 'portal-val-container-css';
    style.textContent =
        '.portal-val-cell {' +
        '  container-type: inline-size;' +
        '  width: 100%;' +
        '  height: 100%;' +
        '  display: flex;' +
        '  align-items: center;' +
        '}' +
        '.portal-val-badges {' +
        '  display: flex;' +
        '  flex-direction: row;' +
        '  flex-wrap: nowrap;' +
        '  align-items: center;' +
        '  gap: 6px;' +
        '  line-height: 1;' +
        '}' +
        '.portal-val-pill {' +
        '  display: inline-flex;' +
        '  align-items: center;' +
        '  justify-content: center;' +
        '  height: 19px;' +
        '  min-height: 19px;' +
        '  max-height: 19px;' +
        '  line-height: 1;' +
        '  font-size: 11px;' +
        '  font-weight: 600;' +
        '  font-variant-numeric: tabular-nums;' +
        '  padding: 0 8px;' +
        '  border-radius: 999px;' +
        '  white-space: nowrap;' +
        '  box-sizing: border-box;' +
        '}' +
        '@container (max-width: 162px) {' +
        '  .portal-val-badges {' +
        '    flex-direction: column;' +
        '    align-items: flex-start;' +
        '    justify-content: center;' +
        '    gap: 2px;' +
        '  }' +
        '  .portal-val-pill {' +
        '    height: 17px;' +
        '    min-height: 17px;' +
        '    max-height: 17px;' +
        '    padding: 0 7px;' +
        '  }' +
        '}';
    document.head.appendChild(style);
})();

dagcomponentfuncs.ValidationRenderer = function (props) {
    var data = props.data || {};
    var errors = data.error_count;
    var warnings = data.warning_count;

    if (errors === null || errors === undefined) {
        return React.createElement(
            'span',
            { style: { color: '#777', fontStyle: 'italic', fontSize: '0.85em', lineHeight: '1.2' } },
            'Not validated'
        );
    }

    if (errors === 0 && (!warnings || warnings === 0)) {
        return React.createElement(
            'div',
            { className: 'portal-val-cell' },
            React.createElement(
                'span',
                {
                    className: 'portal-val-pill',
                    title: 'No validation errors or warnings',
                    style: {
                        backgroundColor: 'rgba(56, 217, 169, 0.14)',
                        border: '1px solid rgba(56, 217, 169, 0.50)',
                        color: '#63e6be',
                    }
                },
                '✓ Valid'
            )
        );
    }

    var badges = [];
    var tooltipParts = [];

    if (errors > 0) {
        var fullErr = errors + (errors === 1 ? ' error' : ' errors');
        tooltipParts.push(fullErr);
        badges.push(
            React.createElement(
                'span',
                {
                    key: 'err',
                    className: 'portal-val-pill',
                    style: {
                        backgroundColor: 'rgba(247, 111, 111, 0.16)',
                        border: '1px solid rgba(247, 111, 111, 0.55)',
                        color: '#ff8787',
                    }
                },
                fullErr
            )
        );
    }

    if (warnings > 0) {
        var fullWarn = warnings + (warnings === 1 ? ' warning' : ' warnings');
        tooltipParts.push(fullWarn);
        badges.push(
            React.createElement(
                'span',
                {
                    key: 'warn',
                    className: 'portal-val-pill',
                    style: {
                        backgroundColor: 'rgba(247, 180, 79, 0.14)',
                        border: '1px solid rgba(247, 180, 79, 0.50)',
                        color: '#ffc078',
                    }
                },
                fullWarn
            )
        );
    }

    return React.createElement(
        'div',
        { className: 'portal-val-cell', title: tooltipParts.join(', ') },
        React.createElement('div', { className: 'portal-val-badges' }, badges)
    );
};

dagcomponentfuncs.DateSubmittedRenderer = function (props) {
    if (!props.value) {
        return null;
    }

    var lines = String(props.value).split('\n').filter(function (l) {
        return l.trim().length > 0;
    });

    return React.createElement(
        'div',
        {
            style: {
                display: 'flex',
                flexDirection: 'column',
                justifyContent: 'center',
                gap: '6px',
                padding: '6px 0',
                lineHeight: '1.25',
            }
        },
        lines.map(function (line, idx) {
            var sepIdx = line.indexOf(': ');
            if (sepIdx === -1) {
                return React.createElement(
                    'div',
                    { key: idx, style: { whiteSpace: 'nowrap', fontSize: '12px', color: '#9ca3af' } },
                    line
                );
            }
            var entity = line.slice(0, sepIdx);
            var timestamp = line.slice(sepIdx + 2);
            return React.createElement(
                'div',
                {
                    key: idx,
                    style: {
                        display: 'flex',
                        alignItems: 'baseline',
                        gap: '6px',
                        whiteSpace: 'nowrap',
                        fontSize: '12px',
                    }
                },
                React.createElement(
                    'span',
                    { style: { fontWeight: '600', color: '#e5e7eb' } },
                    entity + ':'
                ),
                React.createElement(
                    'span',
                    { style: { color: '#9ca3af', fontVariantNumeric: 'tabular-nums' } },
                    timestamp
                )
            );
        })
    );
};

// ===================================================================
// AG Grid Comparators
// ===================================================================
var dagfuncs = window.dashAgGridFunctions = window.dashAgGridFunctions || {};

dagfuncs.compareLastSubmitted = function (valueA, valueB, nodeA, nodeB, isDescending) {
    var tsA = (nodeA && nodeA.data && Number(nodeA.data.last_submitted_ts)) || 0;
    var tsB = (nodeB && nodeB.data && Number(nodeB.data.last_submitted_ts)) || 0;

    // Keep unsubmitted rows (0) at the bottom regardless of sort direction
    if (tsA === 0 && tsB === 0) return 0;
    if (tsA === 0) return isDescending ? -1 : 1;
    if (tsB === 0) return isDescending ? 1 : -1;

    return tsA - tsB;
};