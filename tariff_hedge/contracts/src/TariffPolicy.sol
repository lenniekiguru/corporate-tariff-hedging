// SPDX-License-Identifier: MIT
pragma solidity ^0.8.26;

/// Minimal interfaces for Polymarket's settlement layer on Polygon:
/// outcome shares are ERC-1155 positions in Gnosis's Conditional Tokens (CTF),
/// and UMA's adapter writes each market's result into the CTF when it resolves.
interface IERC20 {
    function balanceOf(address) external view returns (uint256);
    function transfer(address to, uint256 amount) external returns (bool);
}

interface IConditionalTokens {
    function payoutDenominator(bytes32 conditionId) external view returns (uint256);
    function balanceOf(address owner, uint256 id) external view returns (uint256);
    function redeemPositions(IERC20 collateral, bytes32 parentCollectionId, bytes32 conditionId, uint256[] calldata indexSets) external;
    function safeTransferFrom(address from, address to, uint256 id, uint256 amount, bytes calldata data) external;
}

/// @title TariffPolicy
/// @notice A tariff insurance policy for one importer, written as a contract.
///         It holds a ladder of "No deal by <month end>" shares and, when UMA
///         settles each market, turns them into USDC and sends it to the importer.
///         Anyone can trigger a payout, but the money can only go to the importer.
contract TariffPolicy {
    struct Leg {
        string label;          // e.g. "No deal by Oct 31"
        bytes32 conditionId;   // the market's condition in the CTF
        uint256 positionId;    // ERC-1155 id of the "No" share
        uint256 indexSet;      // which outcome slot "No" is (2 for Polymarket binaries)
        uint256 shares;        // shares the policy holds
        uint256 paid;          // USDC sent to the importer for this leg
        bool closed;           // settled or released
    }

    IConditionalTokens public immutable ctf;
    IERC20 public immutable usdc;
    address public immutable insured;
    Leg[] public legs;
    mapping(uint256 => uint256) private legOf; // positionId => leg index + 1
    bool private redeeming;

    event Funded(uint256 indexed leg, uint256 shares);
    event Paid(uint256 indexed leg, string label, uint256 usdc, address triggeredBy);
    event Released(uint256 indexed leg, uint256 shares);

    error NotInsured();
    error UnknownShare();
    error NotResolved();
    error LegClosed();

    constructor(IConditionalTokens _ctf, IERC20 _usdc, address _insured, Leg[] memory _legs) {
        ctf = _ctf;
        usdc = _usdc;
        insured = _insured;
        for (uint256 i = 0; i < _legs.length; i++) {
            legs.push(Leg(_legs[i].label, _legs[i].conditionId, _legs[i].positionId, _legs[i].indexSet, 0, 0, false));
            legOf[_legs[i].positionId] = i + 1;
        }
    }

    function legCount() external view returns (uint256) {
        return legs.length;
    }

    /// Shares arrive by a normal ERC-1155 transfer. Only the ladder's own shares are accepted.
    function onERC1155Received(address, address, uint256 id, uint256 amount, bytes calldata) external returns (bytes4) {
        if (redeeming) return this.onERC1155Received.selector;
        if (msg.sender != address(ctf)) revert UnknownShare();
        uint256 k = legOf[id];
        if (k == 0) revert UnknownShare();
        Leg storage leg = legs[k - 1];
        if (leg.closed) revert LegClosed();
        leg.shares += amount;
        emit Funded(k - 1, amount);
        return this.onERC1155Received.selector;
    }

    function onERC1155BatchReceived(address, address, uint256[] calldata, uint256[] calldata, bytes calldata) external pure returns (bytes4) {
        revert UnknownShare();
    }

    function supportsInterface(bytes4 id) external pure returns (bool) {
        return id == 0x4e2312e0 || id == 0x01ffc9a7; // ERC1155Receiver, ERC165
    }

    /// After UMA settles a leg's market, anyone (the importer, a keeper bot, us) can call this.
    /// "No" won: the importer gets $1 per share. A deal came: the leg pays 0, as insurance should.
    function settle(uint256 i) external {
        Leg storage leg = legs[i];
        if (leg.closed) revert LegClosed();
        if (ctf.payoutDenominator(leg.conditionId) == 0) revert NotResolved();
        leg.closed = true;
        uint256 before = usdc.balanceOf(address(this));
        uint256[] memory sets = new uint256[](1);
        sets[0] = leg.indexSet;
        redeeming = true;
        ctf.redeemPositions(usdc, bytes32(0), leg.conditionId, sets);
        redeeming = false;
        uint256 amount = usdc.balanceOf(address(this)) - before;
        leg.paid = amount;
        if (amount > 0) require(usdc.transfer(insured, amount), "transfer failed");
        emit Paid(i, leg.label, amount, msg.sender);
    }

    /// The importer can always take an unsettled leg back, e.g. to sell it early.
    function release(uint256 i) external {
        if (msg.sender != insured) revert NotInsured();
        Leg storage leg = legs[i];
        if (leg.closed) revert LegClosed();
        leg.closed = true;
        uint256 n = leg.shares;
        leg.shares = 0;
        redeeming = true;
        ctf.safeTransferFrom(address(this), insured, leg.positionId, n, "");
        redeeming = false;
        emit Released(i, n);
    }
}
